"""适配器基类：所有平台都吐同一种 Snapshot。"""
from __future__ import annotations

from typing import Dict, List, Optional


class Snapshot:
    """一次采集结果。

    status: ok / needs_login / error
    posts:  [{post_id, title, url, views, likes, comments, shares, published_at}]
    """

    def __init__(self, status: str = "ok", message: str = "", posts: Optional[List[Dict]] = None,
                 risk: bool = False):
        self.status = status
        self.message = message
        self.posts = posts or []
        self.risk = risk          # 被平台风控了，需要退避一阵再试

    def __repr__(self) -> str:
        return f"<Snapshot {self.status} n={len(self.posts)} {self.message[:40]!r}>"


class Adapter:
    platform = "base"
    label = "未知"

    def fetch(self, account: Dict, ctx: Dict) -> Snapshot:
        raise NotImplementedError
