"""极简 CDP 客户端：连上带 --remote-debugging-port 的 Chrome，开标签页、抓 DOM、抓 XHR JSON。"""
from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from .net import UA
from .platforms_compat import IS_WINDOWS, default_chrome, kill_matching

# 本机调试端口不能走系统代理：macOS 上 urllib 会自动读系统代理设置，
# 结果连 127.0.0.1 都被转发出去，拿到 502。这里强制绕过。
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost,::1")
os.environ["no_proxy"] = os.environ.get("no_proxy") or "127.0.0.1,localhost,::1"


def _load_websocket():
    try:
        import websocket  # noqa: F401

        return websocket
    except ImportError:
        pass
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (os.path.join(here, "vendor"),
                 os.path.join(here, "..", ".dsh-libs"),
                 os.path.join(here, ".dsh-libs")):
        cand = os.path.abspath(cand)
        if os.path.isdir(cand) and cand not in sys.path:
            sys.path.insert(0, cand)
            try:
                import websocket  # noqa: F811

                return websocket
            except ImportError:
                continue
    raise RuntimeError(
        "缺少 websocket-client。装一下：python3 -m pip install --user websocket-client"
    )


# 进程级串行锁：常驻轮询、面板「立即采集一轮」、借 cookie 线程会各自创建
# 独立的 Runner / BrowserPool，但共用同一批 profile 目录和调试端口。若不加锁，
# 一边 acquire 会 kill_profile 掉另一边正在用的 Chrome，CDP websocket 随即断开，
# 报 "socket is already closed"。所有会起/杀浏览器、开 tab 的操作都走这把锁。
CHROME_LOCK = threading.RLock()
# 面板的耗时任务（如逐条深采）置位后，常驻轮询会跳过自己的 cycle，
# 把浏览器让出来，避免深采排在「一轮采 8 个号」后面看起来像卡死。
DEEP_TASK_ACTIVE = threading.Event()


def synchronized(fn):
    """把整个函数体放进 CHROME_LOCK。RLock 可重入，嵌套调用不会死锁。"""
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        with CHROME_LOCK:
            return fn(*args, **kwargs)
    return wrapped


class CDPError(RuntimeError):
    pass


class Tab:
    def __init__(self, ws_url: str, timeout: int = 60):
        websocket = _load_websocket()
        self.ws = websocket.create_connection(ws_url, suppress_origin=True, timeout=timeout)
        self._mid = 0
        self.events: List[Dict[str, Any]] = []
        self.send("Page.enable")
        self.send("Runtime.enable")
        self.send("Network.enable")

    def send(self, method: str, params: Optional[Dict] = None) -> Dict:
        self._mid += 1
        mid = self._mid
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + 60
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if "method" in msg:
                self._record(msg)
        raise CDPError(f"{method}: 等响应超时")

    def _record(self, msg: Dict) -> None:
        if len(self.events) > 4000:
            del self.events[:2000]
        self.events.append(msg)

    def pump(self, seconds: float) -> None:
        """空转一会，把事件收进来（用于让页面的 XHR 跑完）。"""
        self.ws.settimeout(0.15)
        end = time.time() + seconds
        try:
            while time.time() < end:
                try:
                    msg = json.loads(self.ws.recv())
                except Exception:
                    continue
                if "method" in msg:
                    self._record(msg)
        finally:
            self.ws.settimeout(60)

    def goto(self, url: str, wait: float = 4.0, timeout: float = 40.0,
             settle: str = "complete") -> None:
        self.send("Page.navigate", {"url": url})
        start = time.time()
        while time.time() - start < timeout:
            try:
                state = self.eval("document.readyState")
                if state == settle or (settle != "complete" and state == "complete"):
                    break
            except Exception:
                pass
            time.sleep(0.4)
        time.sleep(wait)

    def eval(self, expr: str, await_promise: bool = False):
        r = self.send(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": await_promise,
             "userGesture": True},
        )
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            return None
        return res.get("value")

    def text(self) -> str:
        return self.eval("document.body ? document.body.innerText : ''") or ""

    def url(self) -> str:
        return self.eval("location.href") or ""

    def captured_json(self, url_filters: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """把这次网络请求里命中的 JSON 响应体捞出来（url_filters 是子串匹配）。"""
        out: List[Dict[str, Any]] = []
        for ev in list(self.events):
            if ev.get("method") != "Network.responseReceived":
                continue
            resp = ev.get("params", {}).get("response", {})
            url = resp.get("url", "")
            if url_filters and not any(f in url for f in url_filters):
                continue
            mime = resp.get("mimeType", "")
            if "json" not in mime:
                continue
            try:
                body = self.send("Network.getResponseBody", {"requestId": ev["params"]["requestId"]})
                parsed = json.loads(body.get("body", ""))
            except Exception:
                continue
            out.append({"url": url, "json": parsed})
        return out

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class Browser:
    """管理一个开启了远程调试的 Chrome。"""

    def __init__(self, port: int = 9333, profile_dir: str = ".chrome-viral", chrome: str = "",
                 args: Optional[List[str]] = None):
        self.port = port
        self.profile_dir = os.path.abspath(profile_dir)
        self.chrome = chrome or default_chrome()
        self.args = list(args or [])
        self._proc = None

    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def is_headless(self) -> Optional[bool]:
        """看 DevTools 暴露的 UA：无头实例会带 HeadlessChrome。"""
        try:
            with urllib.request.urlopen(self.base() + "/json/version", timeout=3) as resp:
                payload = json.loads(resp.read().decode("utf-8", "ignore"))
            return "HeadlessChrome" in (payload.get("User-Agent") or "")
        except Exception:
            return None

    def alive(self) -> bool:
        try:
            with urllib.request.urlopen(self.base() + "/json/version", timeout=2) as resp:
                return resp.status == 200
        except Exception:
            return False

    def launch(self, url: str = "about:blank", headless: bool = False,
               timeout: float = 90.0) -> bool:
        """拉一个 Chrome。headless=True 时完全不弹窗（真正静默）。"""
        if self.alive():
            return True
        if not os.path.exists(self.chrome):
            return False
        os.makedirs(self.profile_dir, exist_ok=True)

        extra = list(self.args)
        if headless:
            extra += ["--headless=new", "--disable-gpu", "--mute-audio", "--hide-scrollbars"]
        argv = [
            self.chrome,
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate",
            "--window-size=1440,1000",
        ] + extra + [url]

        # Chrome 自己的错误单独落盘，起不来的时候能查原因（之前全丢进 /dev/null 了）
        log_path = os.path.join(os.path.dirname(self.profile_dir),
                                os.path.basename(self.profile_dir) + ".chrome.log")
        logf = open(log_path, "ab")
        try:
            self._proc = subprocess.Popen(argv, stdout=logf, stderr=logf, start_new_session=True)
        finally:
            logf.close()

        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.alive():
                return True
            time.sleep(0.5)
        return False

    def tabs(self) -> List[Dict]:
        try:
            with urllib.request.urlopen(self.base() + "/json/list", timeout=3) as resp:
                return json.loads(resp.read().decode())
        except Exception:
            return []

    def open(self, url: str = "about:blank", mobile: bool = False) -> Tab:
        req = urllib.request.Request(
            self.base() + "/json/new?" + urllib.parse.quote(url, safe=""), method="PUT"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            info = json.loads(resp.read().decode())
        tab = Tab(info["webSocketDebuggerUrl"])
        tab.send("Network.setUserAgentOverride", {"userAgent": UA, "acceptLanguage": "zh-CN,zh;q=0.9"})
        w, h = (390, 844) if mobile else (1440, 1000)
        tab.send("Emulation.setDeviceMetricsOverride",
                 {"width": w, "height": h, "deviceScaleFactor": 2, "mobile": mobile})
        return tab

    def open_url(self, url: str, wait: float = 4.0, mobile: bool = False) -> Tab:
        tab = self.open("about:blank", mobile=mobile)
        tab.goto(url, wait=wait)
        return tab

    def kill(self, grace: float = 5.0) -> None:
        """杀掉自己拉起的整个 Chrome 进程组（主进程 + 所有 helper）。

        launch 用了 start_new_session=True，所以 pid 就是 pgid；按组杀才能
        把渲染/GPU helper 一起带走，既不残留孤儿，也不会误伤别的 profile
        或用户自己开的 Chrome。之前那种「按名字全局 pkill helper」会把
        别的账号正在用的 CDP 连接一起打断（socket is already closed）。
        """
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        if IS_WINDOWS or not hasattr(os, "killpg"):
            # Windows 没有进程组概念：结束主进程即可（ helper 随主进程退出）。
            try:
                proc.terminate()
                proc.wait(timeout=grace)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            # macOS / Linux：整个进程组一起结束，helper 不留孤儿也不误伤别人。
            for sig in (15, 9):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError, OSError):
                    break
                try:
                    proc.wait(timeout=grace if sig == 15 else 2)
                    break
                except Exception:
                    continue
        for _ in range(10):
            if not self.alive():
                break
            time.sleep(0.3)


class BrowserPool:
    """矩阵号 = 一堆互相独立的 Chrome profile。

    每个账号一个 profile 目录，各自登录各自的号；按需拉起、超量/空闲回收，
    不然开二十个 Chrome 内存直接爆。
    """

    def __init__(self, cfg: Dict):
        b = (cfg or {}).get("browser") or {}
        self.chrome = b.get("chrome") or ""
        self.args = list(b.get("args") or [])
        self.profile_root = os.path.abspath(b.get("profile_root") or ".chrome-profiles")
        self.base_port = int(b.get("base_port") or 9333)
        self.max_concurrent = max(1, int(b.get("max_concurrent") or 2))
        self.headless = bool(b.get("headless", True))
        self.launch_timeout = float(b.get("launch_timeout_sec") or 90)
        self._modes: Dict[str, bool] = {}
        self.idle_seconds = float(b.get("idle_minutes") or 15) * 60
        self._browsers: Dict[str, Browser] = {}
        self._used: Dict[str, float] = {}
        self._ports: Dict[str, int] = {}
        self._load_ports()

    # ---- 端口分配（落盘，重启后不变） ----
    def _ports_file(self) -> str:
        return os.path.join(self.profile_root, "ports.json")

    def _load_ports(self) -> None:
        try:
            with open(self._ports_file(), "r", encoding="utf-8") as fh:
                self._ports = {str(k): int(v) for k, v in json.load(fh).items()}
        except Exception:
            self._ports = {}

    def _save_ports(self) -> None:
        os.makedirs(self.profile_root, exist_ok=True)
        with open(self._ports_file(), "w", encoding="utf-8") as fh:
            json.dump(self._ports, fh, ensure_ascii=False, indent=2)

    def port_for(self, key: str) -> int:
        if key in self._ports:
            return self._ports[key]
        used = set(self._ports.values())
        port = self.base_port
        while port in used:
            port += 1
        if len(self._ports) >= 40:
            raise RuntimeError(f"profile 太多（{len(self._ports)} 个），端口不够分了")
        self._ports[key] = port
        self._save_ports()
        return port

    def profile_dir(self, key: str) -> str:
        return os.path.join(self.profile_root, key)

    def browser_for(self, key: str) -> Browser:
        if key not in self._browsers:
            self._browsers[key] = Browser(
                port=self.port_for(key), profile_dir=self.profile_dir(key),
                chrome=self.chrome, args=self.args,
            )
        return self._browsers[key]

    # ---- 生命周期 ----
    @synchronized
    def kill_profile(self, key: str, wait: float = 8.0) -> bool:
        """按 profile 目录强杀 Chrome——哪怕它是别的进程起的（比如服务里的无头实例）。"""
        browser = self.browser_for(key)
        if browser._proc is not None:
            browser.kill()
        if not browser.alive():
            return True
        try:
            kill_matching(f"--user-data-dir={browser.profile_dir}")
        except Exception:
            pass
        deadline = time.time() + wait
        while time.time() < deadline:
            if not browser.alive():
                break
            time.sleep(0.4)
        # helper 已由 Browser.kill() 按进程组一并带走；这里不再按名字全局
        # pkill "Chrome for Testing Helper"——那会把别的 profile 正在用的
        # 浏览器一起杀掉，导致采集中的 CDP websocket 断开。
        return not browser.alive()

    @synchronized
    def acquire(self, key: str, headless: Optional[bool] = None) -> Browser:
        """拿一个 profile 的 Chrome。headless=None 用配置默认值；登录时传 False 强制出窗口。"""
        want_headless = self.headless if headless is None else headless
        self.evict_if_needed(keep=key)
        browser = self.browser_for(key)

        # 一律先杀掉这个 profile 下的旧实例再启动。
        # 之前是「活着就复用」，但实例可能已经僵死（端口没响应但进程还在），
        # 于是每轮都新起一个、旧的一个也杀不掉，最后攒出几百个进程。
        self.kill_profile(key)

        if not browser.alive():
            if not browser.launch("about:blank", headless=want_headless, timeout=self.launch_timeout):
                raise RuntimeError(
                    f"Chrome 起不来（profile {key}，端口 {browser.port}）。"
                    f"看日志：{os.path.dirname(browser.profile_dir)}/{key}.chrome.log"
                )
        self._modes[key] = want_headless
        self._used[key] = time.time()
        return browser

    @synchronized
    def evict_if_needed(self, keep: str = "") -> None:
        self.evict_idle()
        alive = [k for k, b in self._browsers.items() if k != keep and b.alive()]
        over = len(alive) + (1 if keep else 0) - self.max_concurrent
        if over <= 0:
            return
        victims = sorted(alive, key=lambda k: self._used.get(k, 0))[:over]
        for key in victims:
            self.kill_profile(key)
            print(f"🧹 回收 Chrome profile {key}（同时最多开 {self.max_concurrent} 个）", flush=True)

    @synchronized
    def evict_idle(self) -> None:
        now = time.time()
        for key, browser in list(self._browsers.items()):
            if now - self._used.get(key, 0) > self.idle_seconds and browser.alive():
                self.kill_profile(key)
                print(f"🧹 空闲回收 Chrome profile {key}", flush=True)

    def acquire_all(self, keys) -> List[str]:
        return [k for k in keys]

    @synchronized
    def close_all(self) -> None:
        for browser in self._browsers.values():
            browser.kill()
        self._browsers.clear()

    @synchronized
    def shutdown_all(self) -> int:
        """每轮采集结束后把所有实例关掉：我们本来每次都会重开，留着只会越积越多。

        只按本项目的 profile_root 匹配，不再全局 pkill helper——避免打断
        借 cookie / 面板采集等其它正在进行的浏览器会话。
        """
        try:
            kill_matching(f"--user-data-dir={self.profile_root}")
            time.sleep(0.5)
        except Exception:
            return 0
        self._browsers.clear()
        self._used.clear()
        self._modes.clear()
        return 1

    @synchronized
    def sweep(self, max_keep: int = 1) -> int:
        """兜底清扫：本项目 profile 目录下，除了最近在用的几个，其余全杀。"""
        alive = [(k, b) for k, b in self._browsers.items() if b.alive()]
        if len(alive) <= max_keep:
            return 0
        alive.sort(key=lambda kv: self._used.get(kv[0], 0), reverse=True)
        killed = 0
        for key, _ in alive[max_keep:]:
            self.kill_profile(key)
            killed += 1
        if killed:
            print(f"🧽 清扫了 {killed} 个多余实例", flush=True)
        return killed

    @synchronized
    def cleanup_orphans(self) -> int:
        """把本项目 profile 目录下的 Chrome 全杀掉——它们可能是上次崩溃/脚本留下的。"""
        try:
            kill_matching(f"--user-data-dir={self.profile_root}")
        except Exception:
            return 0
        time.sleep(1.5)
        self._browsers.clear()
        self._used.clear()
        self._modes.clear()
        return 1

    def status(self) -> List[Dict]:
        return [
            {"profile": k, "port": b.port, "alive": b.alive(),
             "idle_sec": int(time.time() - self._used.get(k, 0))}
            for k, b in self._browsers.items()
        ]
