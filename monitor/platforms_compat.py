"""跨平台适配：Chrome 可执行文件探测 + 进程清理。

同一份代码在 macOS / Linux / Windows 三平台通用，业务逻辑不需要改动。
"""
from __future__ import annotations

import os
import subprocess
import sys
from typing import Optional

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def local_chrome() -> str:
    """项目自带的独立 Chrome（bin/chrome-win64/），跟系统主力 Chrome 完全隔离。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if IS_WINDOWS:
        p = os.path.join(root, "bin", "chrome-win64", "chrome.exe")
    elif IS_MAC:
        p = os.path.join(root, "bin", "chrome-mac", "Google Chrome for Testing.app",
                         "Contents", "MacOS", "Google Chrome for Testing")
    else:
        p = os.path.join(root, "bin", "chrome-linux64", "chrome")
    return p if os.path.isfile(p) else ""


def default_chrome() -> str:
    """按平台返回 Chrome 的默认路径；找不到时返回空串（由调用方报错）。

    优先级：环境变量 > 项目自带独立 Chrome > 系统 Chrome。
    项目自带版优先，保证跑监控时用隔离的实例，不碰主力浏览器。
    """
    if IS_WINDOWS:
        candidates = [
            os.environ.get("CHROME_BIN", ""),
            local_chrome(),
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                         "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                         "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""),
                         "Google", "Chrome", "Application", "chrome.exe"),
        ]
    elif IS_MAC:
        candidates = [
            os.environ.get("CHROME_BIN", ""),
            local_chrome(),
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:  # Linux
        candidates = [
            os.environ.get("CHROME_BIN", ""),
            local_chrome(),
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
            "/snap/bin/chromium",
        ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return ""


def kill_matching(pattern: str, force: bool = False) -> None:
    """按命令行关键字杀掉匹配的浏览器进程；只作用于本项目启动的实例。

    macOS / Linux 用 pkill -f；Windows 用 PowerShell 查命令行后 Stop-Process。
    静默处理所有异常，因为清理失败不该影响主流程。
    """
    try:
        if IS_WINDOWS:
            suffix = "-Force" if force else ""
            ps = (
                "$ErrorActionPreference='SilentlyContinue'; "
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.CommandLine -like '*%s*' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId %s }" % (pattern, suffix)
            )
            # 关键：CREATE_NO_WINDOW + STARTF_USESHOWWINDOW 让 PowerShell 完全静默。
            # 之前直接调 powershell 会在桌面闪一个黑窗，采集时反复出现，非常烦人。
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True,
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
                startupinfo=si,
            )
        else:
            args = ["pkill"]
            if force:
                args.append("-9")
            args += ["-f", pattern]
            subprocess.run(args, capture_output=True, timeout=10)
    except Exception:
        pass
