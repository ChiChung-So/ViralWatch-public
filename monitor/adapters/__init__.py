"""适配器注册表。"""
from __future__ import annotations

from typing import Dict, Optional

from .base import Adapter, Snapshot  # noqa: F401
from .bilibili import BilibiliAdapter
from .creator_center import CreatorCenterAdapter

REGISTRY = {
    "creator_center": CreatorCenterAdapter,
    "bilibili_http": BilibiliAdapter,
}


def build(platform: str, platform_profile: Dict, adapter_name: str = "") -> Optional[Adapter]:
    name = adapter_name or (platform_profile or {}).get("adapter", "creator_center")
    if name == "creator_center":
        if not platform_profile:
            return None
        return CreatorCenterAdapter(platform, platform_profile)
    cls = REGISTRY.get(name)
    return cls() if cls else None


def available() -> Dict[str, str]:
    return {name: cls.__name__ for name, cls in REGISTRY.items()}
