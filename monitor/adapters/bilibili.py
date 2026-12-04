"""B站适配器：走公开 API（wbi 签名），不需要登录就能拿到自己作品的播放量。"""
from __future__ import annotations

import hashlib
import random
import time
import urllib.parse
from typing import Dict, List, Optional, Tuple

from ..net import get_json
from .base import Adapter, Snapshot

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61,
    26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36,
    20, 34, 44, 52,
]

_HEADERS = {
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
}

_wbi_cache: Dict[str, object] = {"keys": None, "ts": 0}
_buvid_cache: Dict[str, object] = {"v": None, "ts": 0}
_shared_cookies: Dict[str, str] = {}


def use_cookies(jar: Dict[str, str]) -> None:
    """借用某个已登录 profile 的 cookie。空字典就是回到匿名。"""
    global _shared_cookies
    _shared_cookies = dict(jar or {})


def _wbi_keys() -> str:
    if _wbi_cache["keys"] and time.time() - float(_wbi_cache["ts"]) < 1800:
        return str(_wbi_cache["keys"])
    nav = get_json("https://api.bilibili.com/x/web-interface/nav", headers=_HEADERS)
    wbi = (nav.get("data") or {}).get("wbi_img") or {}
    img = (wbi.get("img_url") or "").rsplit("/", 1)[-1].split(".")[0]
    sub = (wbi.get("sub_url") or "").rsplit("/", 1)[-1].split(".")[0]
    if not img or not sub:
        raise RuntimeError("拿不到 wbi 密钥（B站接口可能改版了）")
    raw = img + sub
    mixin = "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]
    _wbi_cache["keys"] = mixin
    _wbi_cache["ts"] = time.time()
    return mixin


def _gen_uuid() -> str:
    alphabet = "1234567890ABCDEF"
    blocks = [8, 4, 4, 4, 12]
    return "-".join("".join(random.choice(alphabet) for _ in range(n)) for n in blocks) + "infoc"


def _cookie() -> str:
    """把匿名身份补全：buvid3/buvid4/b_nut/_uuid。只带 buvid3 很容易被 -352。"""
    if _buvid_cache["v"] and time.time() - float(_buvid_cache["ts"]) < 3600:
        return str(_buvid_cache["v"])
    try:
        data = get_json("https://api.bilibili.com/x/frontend/finger/spi", headers=_HEADERS)
        payload = data.get("data") or {}
        b3, b4 = payload.get("b_3"), payload.get("b_4")
        cookie = "; ".join(filter(None, [
            f"buvid3={b3}" if b3 else "",
            f"buvid4={b4}" if b4 else "",
            f"b_nut={int(time.time())}",
            f"_uuid={_gen_uuid()}",
            "b_lsid=" + _gen_uuid().replace("-", "")[:8].upper() + "_" + format(int(time.time() * 1000), "X"),
        ]))
        _buvid_cache["v"] = cookie
        _buvid_cache["ts"] = time.time()
        return cookie
    except Exception:
        _buvid_cache["v"] = None
        return ""


def sign_params(params: Dict) -> str:
    """wbi 签名：排序 → 过滤 !'()* 字符 → 拼 wts → md5(query+mixin_key)。"""
    mixin = _wbi_keys()
    params = dict(params)
    params["wts"] = int(time.time())
    items = []
    for key in sorted(params):
        value = str(params[key])
        value = "".join(ch for ch in value if ch not in "!'()*")
        items.append((key, value))
    query = urllib.parse.urlencode(items)
    params["w_rid"] = hashlib.md5((query + mixin).encode("utf-8")).hexdigest()
    return urllib.parse.urlencode(sorted(params.items()))


def _get(url: str, params: Dict) -> Dict:
    query = sign_params(params)
    headers = dict(_HEADERS)
    merged: Dict[str, str] = {}
    for part in (_cookie() or "").split("; "):
        if "=" in part:
            key, value = part.split("=", 1)
            merged[key.strip()] = value.strip()
    merged.update({k: v for k, v in _shared_cookies.items() if v})   # 登录 cookie 覆盖匿名
    if merged:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in merged.items())
    return get_json(f"{url}?{query}", headers=headers)


def _mid_of(account: Dict) -> Optional[str]:
    raw = str(account.get("handle") or account.get("url") or "").strip()
    digits = "".join(ch for ch in raw if ch.isdigit())
    return digits or None


class BilibiliAdapter(Adapter):
    platform = "bilibili"
    label = "B站"

    def fetch(self, account: Dict, ctx: Dict) -> Snapshot:
        cfg = ctx.get("config") or {}
        profile = cfg.get("bili_cookie_profile") or ""
        if profile:
            from .. import cookies as cookie_store

            jar = cookie_store.load(profile, cfg)
            use_cookies(jar or {})
            if not cookie_store.is_logged_in(jar):
                use_cookies({})
        else:
            use_cookies({})

        mid = _mid_of(account)
        if not mid:
            return Snapshot("error", "没填 B站 UID（handle 填数字 mid，或空间页链接）")

        params = {"mid": mid, "ps": 30, "pn": 1, "order": "pubdate", "platform": "web",
                  "web_location": 1550101}
        # B站风控是概率性的：同一条请求可能一次过、一次被拦，多试几次基本能撞开
        data = None
        last_err = ""
        for attempt in range(3):
            try:
                data = _get("https://api.bilibili.com/x/space/wbi/arc/search", params)
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                time.sleep(5 + attempt * 3 + random.uniform(0, 2))
                continue
            if data.get("code") == 0:
                break
            last_err = f"code={data.get('code')} {data.get('message')}"
            # -352 是概率性的，隔久一点再来一次往往就过了
            time.sleep(5 + attempt * 3 + random.uniform(0, 2))
        if data is None:
            # 412 / -352 都是同一类风控，都该退避，不然越试越死
            risk = ("412" in str(last_err)) or ("-352" in str(last_err))
            return Snapshot("error", f"请求失败：{last_err}", risk=risk)

        code = data.get("code")
        if code == -352:
            return Snapshot("error", "B站风控（-352），先歇一会儿再试", risk=True)
        if code == -404:
            return Snapshot("error", f"找不到 UID={mid} 的空间")
        if code != 0:
            return Snapshot("error", f"B站返回 code={code} msg={data.get('message')}")

        vlist = ((data.get("data") or {}).get("list") or {}).get("vlist") or []
        posts: List[Dict] = []
        for item in vlist:
            # 新版空间接口把数据摊平在 item 上（play / video_review），老的才给 stat
            stat = item.get("stat") or {}
            bvid = item.get("bvid") or ""
            posts.append(
                {
                    "post_id": bvid or str(item.get("aid")),
                    "title": item.get("title") or "",
                    "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
                    "views": stat.get("view", item.get("play")),
                    "likes": stat.get("like"),
                    "comments": stat.get("reply", item.get("video_review")),
                    "shares": stat.get("share"),
                    "published_at": int(item["created"]) if item.get("created") else None,
                }
            )
        if not posts:
            return Snapshot("ok", "这个账号还没有公开作品", [])
        tag = "登录态" if _shared_cookies.get("SESSDATA") else "匿名"
        return Snapshot("ok", f"抓到 {len(posts)} 条（{tag}）", posts)


def resolve_mid(account: Dict) -> Tuple[str, str]:
    return (account.get("handle") or ""), ""
