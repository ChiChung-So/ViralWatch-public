"""配置加载：config.json（账号/规则/通知）+ platforms.json（各平台怎么抓）。"""
from __future__ import annotations

import json
import os
from typing import Any, Dict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS: Dict[str, Any] = {
    "db_path": "data/viralwatch.db",
    "poll_interval_sec": 300,
    "jitter_sec": 45,
    "web": {"host": "127.0.0.1", "port": 8946},
    "browser": {
        "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "base_port": 9333,
        "profile_root": ".chrome-profiles",
        "max_concurrent": 2,
        "idle_minutes": 15,
        "headless": True,
        "launch_timeout_sec": 90,
        "args": [],
    },
    "notify": {"feishu": {"webhook": "", "secret": "", "dry_run": True}},
    "rules": {},
    "accounts": [],
}


def _deep_merge(base: Dict, extra: Dict) -> Dict:
    out = dict(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_json(path: str) -> Dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load(path: str = None) -> Dict[str, Any]:
    path = path or os.path.join(ROOT, "config.json")
    cfg = _deep_merge(DEFAULTS, _read_json(path) if os.path.exists(path) else {})
    cfg["_root"] = ROOT
    cfg["_config_path"] = path
    cfg["db_path"] = cfg["db_path"] if os.path.isabs(cfg["db_path"]) else os.path.join(ROOT, cfg["db_path"])
    b = cfg["browser"]
    b["profile_root"] = (b["profile_root"] if os.path.isabs(b["profile_root"])
                         else os.path.join(ROOT, b["profile_root"]))
    return cfg


def load_platforms() -> Dict[str, Dict]:
    path = os.path.join(ROOT, "platforms.json")
    if not os.path.exists(path):
        return {}
    return _read_json(path)


def _rel(path: str) -> str:
    """写回配置时把项目内的绝对路径变回相对路径，配置文件别被跑成机器专用。"""
    if isinstance(path, str) and os.path.isabs(path) and path.startswith(ROOT + os.sep):
        return os.path.relpath(path, ROOT)
    return path


def save(cfg: Dict[str, Any], path: str = None) -> None:
    path = path or cfg.get("_config_path") or os.path.join(ROOT, "config.json")
    clean = json.loads(json.dumps({k: v for k, v in cfg.items() if not k.startswith("_")}))
    clean["db_path"] = _rel(clean.get("db_path", ""))
    if isinstance(clean.get("browser"), dict):
        clean["browser"]["profile_root"] = _rel(clean["browser"].get("profile_root", ""))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def platform_labels() -> Dict[str, str]:
    """平台中文名统一从 platforms.json 读，别在三个地方各写一份。"""
    labels = {key: value.get("label", key) for key, value in load_platforms().items()}
    labels.setdefault("weibo", "微博")
    labels.setdefault("shipinhao", "视频号")
    return labels


def account_id(account: Dict) -> str:
    return account.get("id") or f"{account.get('platform')}:{account.get('handle') or account.get('name') or 'main'}"
