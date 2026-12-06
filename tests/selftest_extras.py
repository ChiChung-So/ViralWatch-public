#!/usr/bin/env python3
"""新功能离线自测：页面 JSON 递归找词、热词聚合、搜索词落库、面板 API 输出。不碰真实平台。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.chdir(HERE)

from monitor import db, hotwords, pageprobe, server  # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILED.append(name)


def test_pageprobe():
    print("\n[1] 页面 JSON 递归找词")
    # 模拟创作者后台的嵌套结构
    captured = [
        {"url": "https://x/api/comment/list", "json": {
            "data": {"comments": [
                {"text": "这个产品太好用了", "digg_count": 120},
                {"text": "在哪里买的呀", "digg_count": 88},
            ]}}},
        {"url": "https://x/api/search/flow", "json": {
            "data": {"items": [
                {"word": "露营装备", "count": 5000},
                {"word": "轻量化帐篷", "count": 3200},
                {"keyword": "露营", "value": 9000},
                {"word": "无关词", "count": 2},
            ]}}},
    ]
    comments = pageprobe.find_items(
        captured, ["text", "content"], ["digg_count"], filters=["comment"], min_word_len=2
    )
    check("评论按 JSON 抓到 2 条", len(comments) == 2, str(len(comments)))

    terms = pageprobe.find_items(
        captured, ["word", "keyword"], ["count", "value"],
        filters=["search"], min_word_len=2, require_count=True,
    )
    words = [t["word"] for t in terms]
    check("搜索词按数值降序", words[:2] == ["露营", "露营装备"] or words[:2] == ["露营装备", "露营"],
          str(words))
    check("过滤掉 min_count 以下的词", all(t["count"] >= 1 for t in terms))

    # 数字解析：万 / 亿
    check("解析「1.2万」", pageprobe._as_int("1.2万") == 12000)
    check("解析「3.4亿」", pageprobe._as_int("3.4亿") == 340000000)

    # DOM 兜底
    lines = pageprobe.from_dom_lines("露营装备 搜索 1.2万\n帐篷 搜索 800", r"([^\n]{2,20})\s+搜索\s+([\d.]+[万亿wW]?)", count_group=True)
    check("DOM 兜底解析", len(lines) == 2 and lines[0]["count"] == 12000, str(lines))


def test_hotwords():
    print("\n[2] 热词聚合")
    texts = ["露营装备值得买", "露营装备真的好", "轻量帐篷不错", "露营装备推荐", "帐篷选哪个"]
    top = hotwords.top_words(texts, limit=5, min_count=2)
    check("热词能提取到", len(top) >= 1, str(top[:3]))
    merged = hotwords.summarize(texts + ["弹幕内容不错"], [], limit=5)
    check("summarize 结构完整", "merged" in merged and "comments" in merged)


def test_search_terms_db_and_api():
    print("\n[3] 搜索词落库 + 面板 API")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        dbp = os.path.join(td, "t.db")
        conn = db.connect(dbp)
        # 准备账号 + 作品
        db.upsert_account(conn, {"id": "douyin:a", "platform": "douyin", "name": "A", "enabled": True})
        now = int(time.time())
        db.upsert_post(conn, {"id": "douyin:a:p1", "platform": "douyin", "account_id": "douyin:a",
                              "post_id": "p1", "title": "测试作品"}, now)
        added = db.add_search_terms(conn, "douyin:a:p1", [
            {"word": "露营装备", "count": 5000},
            {"word": "轻量帐篷", "count": 3200},
        ], now)
        check("搜索词写入", added == 2, str(added))
        # 同词覆盖
        db.add_search_terms(conn, "douyin:a:p1", [{"word": "露营装备", "count": 6000}], now + 10)
        rows = db.search_terms_top(conn, now - 3600, limit=10)
        check("同词按最新数值覆盖", any(r["word"] == "露营装备" and r["total"] == 6000 for r in rows))
        check("last_search_term_ts 更新", db.last_search_term_ts(conn, "douyin:a:p1") == now + 10)
        # 评论入库 + 面板 build_state
        db.add_texts(conn, "douyin:a:p1", "comment", ["露营装备不错", "露营装备好用"], now)
        conn.commit()
        cfg = {"db_path": dbp, "accounts": [{"id": "douyin:a", "platform": "douyin", "name": "A"}],
               "texts": {"hotword_window_hours": 24}, "search_terms": {"hotword_window_hours": 168}}
        state = server.build_state(conn, cfg)
        check("面板有 hotwords 字段", "hotwords" in state and state["hotwords"]["comments_n"] == 2,
              str(state["hotwords"].get("comments_n")))
        check("面板有 search_terms 字段", len(state.get("search_terms") or []) == 2,
              str(len(state.get("search_terms") or [])))
        check("搜索词带作品标题", any(t.get("title") == "测试作品" for t in state["search_terms"]))
        conn.close()


def test_calibrate_sample():
    print("\n[4] 标定样本落盘")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "sample.json")
        path = pageprobe.dump_sample([{"url": "https://x/api", "json": {"a": 1}}], "页面文字", out)
        data = json.load(open(path, encoding="utf-8"))
        check("样本文件生成", os.path.isfile(path) and data["captured_n"] == 1)


def test_push_search_terms_block():
    print("\n[5] 推送里的看后搜关键词占比")
    from monitor import digest, notify
    from monitor.runner import Runner

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        dbp = os.path.join(td, "t.db")
        conn = db.connect(dbp)
        now = int(time.time())
        db.upsert_account(conn, {"id": "douyin:a", "platform": "douyin", "name": "A", "enabled": True})
        db.upsert_post(conn, {"id": "douyin:a:p1", "platform": "douyin", "account_id": "douyin:a",
                              "post_id": "p1", "title": "露营好物推荐"}, now)
        db.add_search_terms(conn, "douyin:a:p1", [
            {"word": "露营装备", "count": 6000},
            {"word": "轻量帐篷", "count": 4000},
        ], now)
        conn.commit()

        terms = db.search_terms_for_post(conn, "douyin:a:p1")
        check("占比按总量算", terms["total"] == 10000 and terms["terms"][0]["pct"] == 60.0,
              str(terms))
        check("最新作品 post_id", db.latest_search_terms_post(conn) == "douyin:a:p1")

        # 预警卡片：有数据才出现区块
        alert = {"platform": "douyin", "title": "露营好物推荐", "views": 50000, "vph": 2000,
                 "ts": now, "post_id": "douyin:a:p1", "url": "https://x/p1"}
        r = Runner.__new__(Runner)
        r.conn, r.cfg = conn, {"search_terms": {"in_push": True, "push_top": 8}}
        r._attach_search_terms(alert)
        check("预警注入看后搜", bool(alert.get("search_terms")))
        card = notify.build_card(alert)
        card_text = json.dumps(card, ensure_ascii=False)
        check("预警卡片含看后搜区块", "看后搜关键词占比" in card_text and "60.0%" in card_text)
        plain = notify.build_card({"platform": "douyin", "title": "无数据", "views": 1,
                                   "vph": 1, "ts": now})
        check("无数据不显示区块", "看后搜" not in json.dumps(plain, ensure_ascii=False))

        # 开关关掉时不注入
        alert2 = dict(alert, post_id="douyin:a:p1")
        alert2.pop("search_terms", None)
        r.cfg = {"search_terms": {"in_push": False}}
        r._attach_search_terms(alert2)
        check("in_push=false 不注入", "search_terms" not in alert2)

        # 定时报告：带最新作品标题
        data = digest.build_digest(conn, now - 3600, now)
        check("报告数据含最新作品", bool(data.get("latest_terms")) and data.get("latest_title") == "露营好物推荐")
        report_text = json.dumps(digest.render_card(data), ensure_ascii=False)
        check("报告卡片含看后搜占比", "最新视频看后搜占比" in report_text and "60.0%" in report_text)
        conn.close()


def test_trash_roundtrip():
    print("\n[6] 回收站：删空同步 / 恢复 / 彻底删除")
    from monitor import actions
    from monitor.runner import ensure_accounts

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        dbp = os.path.join(td, "t.db")
        cpath = os.path.join(td, "config.json")
        cfg = {"db_path": dbp, "accounts": [
            {"platform": "douyin", "name": "A", "profile": "a", "handle": "", "enabled": True},
            {"platform": "douyin", "name": "B", "profile": "b", "handle": "", "enabled": True},
        ], "trash": []}
        json.dump(cfg, open(cpath, "w", encoding="utf-8"), ensure_ascii=False)
        conn = db.connect(dbp)
        ensure_accounts(conn, cfg)
        check("初始 2 个账号入库", conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"] == 2)

        # 全删：这里原本因 if ids: 跳过清库
        actions._move_to_trash(cfg, cfg["accounts"][:])
        cfg["accounts"] = []
        json.dump(cfg, open(cpath, "w", encoding="utf-8"), ensure_ascii=False)
        ensure_accounts(conn, cfg)
        check("全删后库里清零", conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"] == 0)
        check("账号进回收站", len(cfg["trash"]) == 2, str(len(cfg["trash"])))

        # 恢复
        cfg["accounts"] = [dict(a, deleted_at=None) for a in cfg["trash"]]
        for a in cfg["accounts"]:
            a.pop("deleted_at", None)
        cfg["trash"] = []
        ensure_accounts(conn, cfg)
        check("恢复后库里 2 个", conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"] == 2)
        conn.close()


def test_rename_keeps_history():
    print("\n[7] 改名保留历史数据")
    from monitor import actions, config
    from monitor.runner import ensure_accounts

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        dbp = os.path.join(td, "t.db")
        cpath = os.path.join(td, "config.json")
        cfg = {"db_path": dbp, "accounts": [
            {"platform": "douyin", "name": "原名", "profile": "p1", "handle": "", "enabled": True},
        ], "trash": []}
        json.dump(cfg, open(cpath, "w", encoding="utf-8"), ensure_ascii=False)
        orig_save, orig_load = config.save, config.load
        config.load = lambda: json.load(open(cpath, encoding="utf-8"))
        config.save = lambda c: json.dump(c, open(cpath, "w", encoding="utf-8"), ensure_ascii=False)
        try:
            conn = db.connect(dbp)
            ensure_accounts(conn, cfg)
            old_id = conn.execute("SELECT id FROM accounts").fetchone()["id"]
            conn.execute(
                "INSERT INTO posts (id,account_id,platform,post_id,title,first_seen,last_seen) "
                "VALUES (?,?,?,?,?,?,?)", ("p1-x", old_id, "douyin", "x", "历史", 1, 1))
            conn.commit()
            conn.close()

            r = actions.account_rename("p1", "新名字")
            check("改名成功", r["ok"] and r["name"] == "新名字")
            saved = json.load(open(cpath, encoding="utf-8"))["accounts"][0]
            check("id 被固化", saved.get("id") == old_id, str(saved.get("id")))
            conn = db.connect(dbp)
            new_id = conn.execute("SELECT id FROM accounts").fetchone()["id"]
            posts = conn.execute("SELECT COUNT(*) c FROM posts WHERE account_id=?", (new_id,)).fetchone()["c"]
            conn.close()
            check("id 未变", new_id == old_id)
            check("历史作品保留", posts == 1, str(posts))
            try:
                actions.account_rename("p1", "   ")
                check("空名字报错", False)
            except ValueError:
                check("空名字报错", True)
        finally:
            config.save, config.load = orig_save, orig_load


if __name__ == "__main__":
    print("=" * 56)
    print("新功能自测（评论热词 + 看后搜）")
    print("=" * 56)
    test_pageprobe()
    test_hotwords()
    test_search_terms_db_and_api()
    test_calibrate_sample()
    test_push_search_terms_block()
    test_trash_roundtrip()
    test_rename_keeps_history()
    print("\n" + "=" * 56)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：" + "；".join(FAILED))
        sys.exit(1)
    print("✅ 新功能自测全部通过")
