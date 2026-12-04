#!/usr/bin/env python3
"""生成一份演示数据，先看看面板长什么样（不碰真实库）。

    python3 tests/demo_seed.py            # 写到 data/demo.db
    ./bin/viralwatch --config config.demo.json serve
"""
from __future__ import annotations

import os
import random
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.chdir(HERE)

from monitor import db  # noqa: E402


DEMO = [
    ("douyin", "我的抖音", [
        ("7300000000000000001", "被问爆了的通勤穿搭｜一件顶三件", 186000, 12800),
        ("7300000000000000002", "这个颜色真的显白到离谱", 42300, 2100),
        ("7300000000000000003", "开箱｜今年最满意的一双鞋", 12800, 460),
    ]),
    ("xiaohongshu", "我的小红书", [
        ("6612aa3b000000001e01c4d2", "秋天第一杯｜在家复刻某幸同款", 96000, 7300),
        ("6612aa3b000000001e01c4d3", "打工人早饭五分钟系列", 21400, 980),
    ]),
    ("bilibili", "我的B站", [
        ("BV1xx411c7mD", "花了三个月，我把它做出来了", 233000, 15200),
        ("BV1xx411c7mE", "关于我不推荐这台的三个理由", 31200, 1900),
    ]),
    ("kuaishou", "我的快手", [
        ("3x7abcDEFghi", "老铁们这波操作给几分", 54000, 3300),
    ]),
    ("dewu", "我的得物", [
        ("dw_88213", "这双鞋上脚到底显不显脚大", 8700, 320),
    ]),
]

ALERT_FEED = [
    ("douyin", "被问爆了的通勤穿搭｜一件顶三件", 186000, 12800, 1, ""),
    ("xiaohongshu", "秋天第一杯｜在家复刻某幸同款", 96000, 7300, 1, ""),
    ("bilibili", "花了三个月，我把它做出来了", 233000, 15200, 0, "飞书返回 code=19001 msg=param invalid"),
]


def seed(db_path: str = "data/demo.db") -> str:
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = db.connect(db_path)
    now = int(time.time())
    for platform, name, posts in DEMO:
        account = {"id": f"{platform}:demo", "platform": platform, "name": name,
                   "handle": "demo", "profile": f"{platform}-demo"}
        db.upsert_account(conn, account)
        db.mark_poll(conn, account["id"], "ok")
        for i, (post_id, title, views, vph) in enumerate(posts):
            published = now - random.randint(2, 60) * 3600
            record = {
                "id": f"{platform}:{post_id}", "platform": platform, "account_id": account["id"],
                "post_id": post_id, "title": title, "url": "", "views": views,
                "likes": random.randint(100, 9000), "published_at": published,
            }
            db.upsert_post(conn, record, now)
            db.add_sample(conn, record["id"], now, record)
            # 再补一条 8 小时前的采样，让报告里「这段时间涨了多少」有对比
            earlier = dict(record, views=int(views * random.uniform(0.55, 0.8)))
            db.add_sample(conn, record["id"], now - 8 * 3600, earlier)
            conn.execute(
                "UPDATE posts SET last_vph=?, peak_vph=?, last_seen=? WHERE id=?",
                (vph, vph * 1.3, now, record["id"]),
            )
    for platform, title, views, vph, sent, error in ALERT_FEED:
        db.record_alert(conn, {
            "post_id": f"{platform}:demo", "account_id": f"{platform}:demo", "platform": platform,
            "ts": now - random.randint(3, 300) * 60, "vph": vph, "views": views,
            "title": title, "url": "", "sent": sent, "error": error, "payload": None,
        })
    conn.commit()
    conn.close()
    return os.path.abspath(db_path)


def demo_config(path: str = "config.demo.json", db_path: str = "data/demo.db") -> str:
    import json

    base = json.load(open("config.json", encoding="utf-8"))
    base["db_path"] = db_path
    base["accounts"] = [
        {"platform": p, "name": n, "handle": "demo", "id": f"{p}:demo", "enabled": True,
         "profile": f"{p}-demo"}
        for p, n, _ in DEMO
    ]
    base["notify"]["feishu"]["dry_run"] = True
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(base, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return os.path.abspath(path)


if __name__ == "__main__":
    db_file = seed()
    cfg_file = demo_config()
    print(f"演示库 → {db_file}")
    print(f"演示配置 → {cfg_file}")
    print("看效果：./bin/viralwatch --config config.demo.json serve  然后打开 http://127.0.0.1:8787")
