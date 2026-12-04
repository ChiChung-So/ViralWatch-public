#!/usr/bin/env python3
"""端到端自测：不碰真实平台，用假快照把「采样 → 算增速 → 连续确认 → 推送 → 冷却」整条链路跑一遍。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.chdir(HERE)

from monitor import db  # noqa: E402
from monitor.adapters.base import Snapshot  # noqa: E402
from monitor.runner import Runner  # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILED.append(name)


def fake_cfg(tmpdir):
    return {
        "_root": HERE,
        "db_path": os.path.join(tmpdir, "test.db"),
        "poll_interval_sec": 60,
        "notify": {"feishu": {"webhook": "", "secret": "", "dry_run": True}},
        "rules": {
            "abs_views_per_hour": 1000,
            "min_delta_views": 800,
            "confirm_samples": 2,
            "min_age_minutes": 15,
            "min_window_seconds": 0,
            "max_post_age_hours": 168,
            "cooldown_minutes": 360,
            "escalate_multiple": 1.6,
        },
        "browser": {"base_port": 19333, "profile_root": os.path.join(tmpdir, "profiles"),
                    "chrome": "", "max_concurrent": 1, "idle_minutes": 1},
        "accounts": [{"platform": "douyin", "name": "测试号", "handle": "test",
                      "profile": "t-01", "enabled": True}],
    }


def run():
    tmpdir = tempfile.mkdtemp(prefix="viralwatch-test-")
    os.chdir(HERE)
    published = int(time.time()) - 3600
    views_seq = iter([1000, 2000, 3000, 3500, 9000, 20000])

    runner = Runner(fake_cfg(tmpdir))

    def fake_poll(account):
        try:
            views = next(views_seq)
        except StopIteration:
            views = 9000
        return Snapshot("ok", "fake", [{
            "post_id": "123", "title": "测试作品", "url": "https://example.com/1",
            "views": views, "likes": 1, "comments": 0, "shares": 0,
            "published_at": published,
        }])

    runner.poll = fake_poll

    print("1) 首轮采样（不该告警）")
    s1 = runner.cycle(verbose=False, force=True)
    check("首轮 0 告警", s1["alerts"] == 0, f"alerts={s1['alerts']}")

    time.sleep(1.1)
    print("2) 第二轮 +1000 播放，但只是第 1 次达标（防抖，不该告警）")
    s2 = runner.cycle(verbose=False, force=True)
    check("第 2 轮 0 告警", s2["alerts"] == 0, f"alerts={s2['alerts']}")

    time.sleep(1.1)
    print("3) 第三轮继续涨（连续第 2 次达标 → 应该告警）")
    s3 = runner.cycle(verbose=False, force=True)
    check("第 3 轮 1 条告警", s3["alerts"] == 1, f"alerts={s3['alerts']}")

    conn = runner.conn
    alerts = conn.execute("SELECT * FROM alerts").fetchall()
    check("告警落库 1 条", len(alerts) == 1, f"n={len(alerts)}")
    check("告警标记为已发送", bool(alerts and alerts[0]["sent"]))
    check("增速算得对（≥1000/时）", bool(alerts and alerts[0]["vph"] >= 1000), f"vph={alerts[0]['vph'] if alerts else None}")

    dry = os.path.join(HERE, "logs", "dry-run-alerts.jsonl")
    check("dry-run 写出飞书卡片", os.path.exists(dry) and os.path.getsize(dry) > 0)
    if os.path.exists(dry):
        last = open(dry, encoding="utf-8").read().strip().split("\n")[-1]
        card = json.loads(last)["body"]
        check("卡片标题含「爆款预警」", "爆款预警" in json.dumps(card, ensure_ascii=False))
        check("卡片里有作品链接", "https://example.com/1" in json.dumps(card, ensure_ascii=False))

    time.sleep(1.1)
    print("4) 冷却期内小幅波动（不该重复告警）")
    s4 = runner.cycle(verbose=False, force=True)
    check("第 4 轮 0 告警（冷却生效）", s4["alerts"] == 0, f"alerts={s4['alerts']}")

    time.sleep(1.1)
    print("5) 又冲了一波，先攒够 2 次确认（不该立刻报）")
    s5 = runner.cycle(verbose=False, force=True)
    check("第 5 轮 0 告警（防抖）", s5["alerts"] == 0, f"alerts={s5['alerts']}")

    time.sleep(1.1)
    print("6) 增速再翻倍（冷却期内也该重报）")
    s6 = runner.cycle(verbose=False, force=True)
    check("第 6 轮 1 条告警（升级重报）", s6["alerts"] == 1, f"alerts={s6['alerts']}")

    print("7) 面板数据接口")
    from monitor.server import build_state

    state = build_state(conn, runner.cfg, runner.rules)
    check("state 里有账号", len(state["accounts"]) == 1)
    check("state 里有作品", len(state["posts"]) == 1)
    check("作品带着增速", state["posts"][0]["vph"] >= 1000, f"vph={state['posts'][0]['vph']}")
    check("state 里有告警列表", len(state["alerts"]) == 2, f"n={len(state['alerts'])}")

    shutil.rmtree(tmpdir, ignore_errors=True)
    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项没过：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(run())
