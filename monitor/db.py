"""SQLite 存储层：账号、作品、采样点、告警。"""
from __future__ import annotations

import os
import sqlite3
from typing import Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id           TEXT PRIMARY KEY,
    platform     TEXT NOT NULL,
    name         TEXT,
    handle       TEXT,
    enabled      INTEGER DEFAULT 1,
    last_poll_ts INTEGER,
    last_status  TEXT,
    last_error   TEXT
);

CREATE TABLE IF NOT EXISTS posts (
    id            TEXT PRIMARY KEY,
    platform      TEXT NOT NULL,
    account_id    TEXT NOT NULL,
    post_id       TEXT NOT NULL,
    title         TEXT,
    url           TEXT,
    published_at  INTEGER,
    first_seen    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL,
    views         INTEGER DEFAULT 0,
    likes         INTEGER,
    comments      INTEGER,
    shares        INTEGER,
    last_vph      REAL DEFAULT 0,
    peak_vph      REAL DEFAULT 0,
    above_streak  INTEGER DEFAULT 0,
    last_alert_ts INTEGER,
    last_alert_vph REAL
);
CREATE INDEX IF NOT EXISTS idx_posts_account ON posts(account_id, last_seen DESC);

CREATE TABLE IF NOT EXISTS samples (
    post_id  TEXT NOT NULL,
    ts       INTEGER NOT NULL,
    views    INTEGER,
    likes    INTEGER,
    comments INTEGER,
    shares   INTEGER,
    PRIMARY KEY (post_id, ts)
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id    TEXT,
    account_id TEXT,
    platform   TEXT,
    ts         INTEGER,
    vph        REAL,
    views      INTEGER,
    title      TEXT,
    url        TEXT,
    sent       INTEGER DEFAULT 0,
    error      TEXT,
    payload    TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC);

CREATE TABLE IF NOT EXISTS texts (
    post_id TEXT NOT NULL,
    kind    TEXT NOT NULL,
    hash    TEXT NOT NULL,
    ts      INTEGER NOT NULL,
    content TEXT NOT NULL,
    PRIMARY KEY (post_id, kind, hash)
);
CREATE INDEX IF NOT EXISTS idx_texts_ts ON texts(ts);
CREATE INDEX IF NOT EXISTS idx_texts_post ON texts(post_id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def upsert_account(conn, account: Dict) -> None:
    conn.execute(
        """INSERT INTO accounts (id, platform, name, handle, enabled)
           VALUES (?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
             name=excluded.name, handle=excluded.handle, enabled=excluded.enabled""",
        (
            account["id"],
            account["platform"],
            account.get("name") or account["id"],
            account.get("handle") or "",
            1 if account.get("enabled", True) else 0,
        ),
    )


def mark_poll(conn, account_id: str, status: str, error: Optional[str] = None) -> None:
    from .util import now_ts

    conn.execute(
        "UPDATE accounts SET last_poll_ts=?, last_status=?, last_error=? WHERE id=?",
        (now_ts(), status, (error or "")[:500], account_id),
    )
    conn.commit()


def get_post(conn, post_id: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()


def upsert_post(conn, post: Dict, ts: int) -> sqlite3.Row:
    """写入/更新作品。已存在的作品返回旧行（供增速计算），新作品返回新行。"""
    from .util import now_ts

    old = get_post(conn, post["id"])
    if old is None:
        conn.execute(
            """INSERT INTO posts
               (id, platform, account_id, post_id, title, url, published_at,
                first_seen, last_seen, views, likes, comments, shares)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                post["id"], post["platform"], post["account_id"], post["post_id"],
                post.get("title") or "", post.get("url") or "",
                post.get("published_at"),
                ts, ts,
                post.get("views") or 0, post.get("likes"), post.get("comments"), post.get("shares"),
            ),
        )
    else:
        conn.execute(
            """UPDATE posts SET title=COALESCE(NULLIF(?,''), title),
                   url=COALESCE(NULLIF(?,''), url),
                   published_at=COALESCE(?, published_at),
                   last_seen=?, views=?, likes=COALESCE(?, likes),
                   comments=COALESCE(?, comments), shares=COALESCE(?, shares)
               WHERE id=?""",
            (
                post.get("title") or "", post.get("url") or "", post.get("published_at"),
                ts, post.get("views") or 0,
                post.get("likes"), post.get("comments"), post.get("shares"), post["id"],
            ),
        )
    return get_post(conn, post["id"])


def add_sample(conn, post_id: str, ts: int, post: Dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO samples (post_id, ts, views, likes, comments, shares) VALUES (?,?,?,?,?,?)",
        (post_id, ts, post.get("views"), post.get("likes"), post.get("comments"), post.get("shares")),
    )


def last_samples(conn, post_id: str, limit: int = 2) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM samples WHERE post_id=? ORDER BY ts DESC LIMIT ?", (post_id, limit)
    ).fetchall()


def update_velocity(conn, post_id: str, vph: float, peak: float, streak: int) -> None:
    conn.execute(
        "UPDATE posts SET last_vph=?, peak_vph=?, above_streak=? WHERE id=?",
        (vph, peak, streak, post_id),
    )


def record_alert(conn, alert: Dict) -> int:
    cur = conn.execute(
        """INSERT INTO alerts (post_id, account_id, platform, ts, vph, views, title, url, sent, error, payload)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            alert["post_id"], alert["account_id"], alert["platform"], alert["ts"],
            alert["vph"], alert["views"], alert.get("title"), alert.get("url"),
            1 if alert.get("sent") else 0, alert.get("error"), alert.get("payload"),
        ),
    )
    conn.commit()
    return cur.lastrowid


def add_texts(conn, post_id: str, kind: str, contents, ts: int) -> int:
    """存评论/弹幕，同样的内容不会重复入库。返回新增条数。"""
    import hashlib

    added = 0
    for content in contents:
        content = (content or "").strip()
        if not content:
            continue
        digest = hashlib.md5(content.encode("utf-8")).hexdigest()[:16]
        cur = conn.execute(
            "INSERT OR IGNORE INTO texts (post_id, kind, hash, ts, content) VALUES (?,?,?,?,?)",
            (post_id, kind, digest, ts, content),
        )
        added += cur.rowcount
    return added


def texts_in_window(conn, from_ts: int, to_ts: Optional[int] = None):
    to_ts = to_ts or int(__import__("time").time())
    return conn.execute(
        "SELECT post_id, kind, content FROM texts WHERE ts >= ? AND ts <= ?", (from_ts, to_ts)
    ).fetchall()


def texts_count(conn, post_id: str) -> int:
    row = conn.execute("SELECT COUNT(*) c FROM texts WHERE post_id=?", (post_id,)).fetchone()
    return row["c"] if row else 0


def last_text_ts(conn, post_id: str) -> int:
    row = conn.execute("SELECT MAX(ts) m FROM texts WHERE post_id=?", (post_id,)).fetchone()
    return int(row["m"] or 0) if row else 0


def get_meta(conn, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
    conn.commit()


def account_baseline(conn, account_id: str, days: int = 14) -> Optional[float]:
    """该账号近 N 天「每条作品的播放增速」中位数，作为自身基线。"""
    rows = conn.execute(
        """SELECT p.post_id, s.ts, s.views FROM samples s JOIN posts p ON p.id = s.post_id
           WHERE p.account_id=? AND s.ts > strftime('%s','now') - ?""",
        (account_id, days * 86400),
    ).fetchall()
    by_post: Dict[str, List] = {}
    for r in rows:
        by_post.setdefault(r["post_id"], []).append((r["ts"], r["views"] or 0))
    vphs: List[float] = []
    for ts_list in by_post.values():
        ts_list.sort()
        for (t0, v0), (t1, v1) in zip(ts_list, ts_list[1:]):
            dt = (t1 - t0) / 3600.0
            if 0.05 <= dt <= 6:
                vphs.append(max(0.0, (v1 - v0) / dt))
    if len(vphs) < 5:
        return None
    vphs.sort()
    return vphs[len(vphs) // 2]
