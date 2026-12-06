"""从已登录的 Chrome profile 里借 B站 cookie。

思路：匿名访问 B站 空间接口必然被 -352 概率性拦；但只要请求头上带着**任意一个登录用户**
的 SESSDATA，风控就宽松得多。所以不用把三个号都登一遍——登一个，把 cookie 借给接口用。
"""
from __future__ import annotations

import json
import os
import time
from typing import Dict, Optional

WANTED = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5",
          "buvid3", "buvid4", "b_nut", "_uuid", "sid")


def _path(profile: str, cfg: Dict) -> str:
    root = (cfg or {}).get("_root") or os.getcwd()
    return os.path.join(root, "data", f"cookies-{profile}.json")


def save(profile: str, jar: Dict[str, str], cfg: Dict) -> str:
    path = _path(profile, cfg)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"profile": profile, "ts": int(time.time()), "cookies": jar}, fh,
                  ensure_ascii=False, indent=2)
    return path


def load(profile: str, cfg: Dict) -> Optional[Dict[str, str]]:
    path = _path(profile, cfg)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        return payload.get("cookies") or None
    except Exception:
        return None


def age_hours(profile: str, cfg: Dict) -> Optional[float]:
    path = _path(profile, cfg)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return (time.time() - float(json.load(fh).get("ts") or 0)) / 3600
    except Exception:
        return None


def harvest(profile: str, cfg: Dict, headless: bool = True, pool=None) -> Dict[str, str]:
    """打开这个 profile 的 Chrome，把这几个 cookie 读出来。没登录就返回空。

    pool 可传入调用方已有的 BrowserPool；常驻服务传入自己的池，避免另起一个
    池去抢同一批 profile（之前就是两个池互相 kill 导致 socket closed）。
    """
    from .browser import BrowserPool

    own_pool = pool is None
    pool = pool or BrowserPool(cfg)
    browser = pool.browser_for(profile)
    was_running = browser.alive()          # 之前就在跑就别杀，可能是采集在用
    browser = pool.acquire(profile, headless=headless)
    tab = browser.open_url("https://www.bilibili.com", wait=2)
    try:
        raw = tab.send("Network.getCookies", {"urls": ["https://www.bilibili.com", "https://api.bilibili.com"]})
    finally:
        tab.close()
        if own_pool and not was_running:
            # 临时池、且是为了读 cookie 才拉起来的 Chrome，读完必须关掉；
            # 复用调用方池时交给池自己的回收策略处理，不要在这里杀。
            browser.kill()
        if own_pool:
            pool.close_all()

    jar: Dict[str, str] = {}
    for item in raw.get("cookies") or []:
        name = item.get("name")
        if name in WANTED:
            jar[name] = item.get("value") or ""
    return jar


def cookie_header(jar: Dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items() if v)


def is_logged_in(jar: Optional[Dict[str, str]]) -> bool:
    return bool(jar and jar.get("SESSDATA"))
