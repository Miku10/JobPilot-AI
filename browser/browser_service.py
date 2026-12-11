"""BrowserService:隔离 Chrome Profile 进程管理 + 受控 CDP 会话(docs02 5.2/5.5)。

- subprocess 启动独立 Chromium(专用 user-data-dir,非用户日常 Profile);
- --remote-debugging-port=0 随机端口,仅绑 127.0.0.1;
- endpoint 只存进程内存,不写日志不外发;
- 用户可随时停止/断开/删除 Profile。
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path

import httpx

from .. import config
from ..security import audit, sanitizer
from .cdp_client import CDPClient

log = logging.getLogger("jobpilot.browser")

CHROMIUM_CANDIDATES = [
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
]


def find_browser_binary(explicit: str | None = None) -> str | None:
    if explicit and Path(explicit).exists():
        return explicit
    for c in CHROMIUM_CANDIDATES:
        if Path(c).exists():
            return c
    return None


def _iter_profile_pids(profile_dir: Path) -> list[int]:
    """列出命令行中包含该 profile 目录的进程 PID。

    不依赖我们跟踪的 Popen 句柄:Linux 上 /usr/lib/chromium/chromium 是包装脚本,
    会 fork 出真实浏览器进程,只杀包装 PID 会留下孤儿并占住 SingletonLock。
    """
    import os
    import subprocess
    import sys

    target = str(profile_dir)
    pids: list[int] = []
    my = os.getpid()
    if sys.platform == "win32":
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "
                 '"*' + target + '*" } | ForEach-Object { $_.ProcessId }'],
                capture_output=True, text=True, timeout=20)
            pids = [int(x) for x in (out.stdout or "").split() if x.strip().isdigit()]
        except Exception:
            pids = []
    else:
        try:
            out = subprocess.run(["ps", "-Ao", "pid=,args="], capture_output=True, text=True, timeout=20)
            for line in (out.stdout or "").splitlines():
                line = line.strip()
                if target not in line:
                    continue
                head = line.split(" ", 1)
                if not head or not head[0].isdigit():
                    continue
                pid = int(head[0])
                args = head[1] if len(head) > 1 else ""
                if pid == my or args.startswith("ps ") or "pgrep" in args:
                    continue          # 排除自身与查询命令本身
                pids.append(pid)
        except Exception:
            pids = []
    return sorted(set(pids))


def _reap_profile(profile_dir: Path, grace_s: float = 4.0) -> int:
    """终止仍占用该 profile 的浏览器进程:先 TERM,超时再 KILL。"""
    import os
    import signal
    import sys
    import time as _t

    pids = _iter_profile_pids(profile_dir)
    if not pids:
        return 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    if sys.platform == "win32":
        for pid in pids:
            try:
                import subprocess
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=10)
            except Exception:
                pass
    deadline = _t.time() + grace_s
    while _t.time() < deadline:
        if not _iter_profile_pids(profile_dir):
            break
        _t.sleep(0.2)
    for pid in _iter_profile_pids(profile_dir):
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    return len(pids)


def _clear_singleton_files(profile_dir: Path) -> None:
    """清理单例锁(仅在确认无存活实例后调用,否则会破坏正在使用的会话)。"""
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (profile_dir / name).unlink(missing_ok=True)
        except Exception:
            pass



class BrowserSession:
    """一个隔离浏览器会话(单实例模型)。"""

    def __init__(self, profile_id: str, binary: str, headless: bool = False):
        self.profile_id = profile_id
        self.binary = binary
        self.headless = headless
        self.profile_dir = config.DATA_DIR / "browser-profiles" / profile_id
        self.process = None
        self.cdp: CDPClient | None = None
        self.endpoint: str | None = None  # 仅内存
        self.started_at: float | None = None

    async def start(self) -> dict:
        import subprocess
        import sys

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        if self.process and self.process.poll() is None:
            return {"ok": True, "already_running": True, "endpoint": self.endpoint}

        # 关键修复:先清扫仍占用该 profile 的孤儿浏览器实例。
        # 否则新启动的浏览器会把请求移交给存活实例后自行退出,
        # DevToolsActivePort 永远不会生成,表现为"CDP 启动超时"。
        reaped = _reap_profile(self.profile_dir)
        if reaped:
            log.warning("已清理 %d 个仍占用该 profile 的残留浏览器进程", reaped)
        _clear_singleton_files(self.profile_dir)
        # 端口文件必须在启动前删除:存活实例不会重写它
        try:
            (self.profile_dir / "DevToolsActivePort").unlink(missing_ok=True)
        except Exception:
            pass
        args = [
            self.binary,
            f"--user-data-dir={self.profile_dir}",
            "--remote-debugging-port=0",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-crash-reporter",
            "--disable-features=Translate",
            "--disable-blink-features=AutomationControlled",
            "--lang=zh-CN",
            "--no-sandbox",
            "--headless=new",   # 后台一律无头:真实画面通过应用端实时画面展示
            "--disable-gpu",
            "--window-size=1366,900",
            "about:blank",
        ]
        popen_kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                        "stdin": subprocess.DEVNULL, "close_fds": True}
        if sys.platform == "win32":
            # Windows:detached 启动避免启动器交接问题(实测:DETACHED 才能可靠产出 DevToolsActivePort)
            popen_kwargs["creationflags"] = 0x00000008 | subprocess.CREATE_NEW_PROCESS_GROUP  # DETACHED_PROCESS
        else:
            popen_kwargs["start_new_session"] = True
        port_file = self.profile_dir / "DevToolsActivePort"
        deadline_s = float(os.environ.get("JOBPILOT_BROWSER_START_TIMEOUT", "35"))

        async def wait_endpoint() -> bool:
            """以 DevToolsActivePort 文件出现为准。

            启动器(Windows chrome.exe / Linux chromium 包装脚本)交接后退出是正常现象,
            父进程退出不代表浏览器失败,因此不能据此提前判定。
            """
            deadline = time.monotonic() + deadline_s
            while time.monotonic() < deadline:
                if port_file.exists():
                    try:
                        lines = port_file.read_text(encoding="utf-8").splitlines()
                    except OSError:
                        lines = []
                    if lines and lines[0].isdigit():
                        self.endpoint = f"http://127.0.0.1:{int(lines[0])}"
                        return True
                await asyncio.sleep(0.2)
            return False

        self.process = subprocess.Popen(args, **popen_kwargs)
        if not await wait_endpoint():
            # 一次自愈:清扫孤儿与残留锁后重试启动
            log.warning("首次启动未拿到 CDP 端点,清理残留后重试一次")
            try:
                self.process.terminate()
            except Exception:
                pass
            self.process = None
            _reap_profile(self.profile_dir)
            _clear_singleton_files(self.profile_dir)
            try:
                port_file.unlink(missing_ok=True)
            except Exception:
                pass
            self.process = subprocess.Popen(args, **popen_kwargs)
            if not await wait_endpoint():
                alive = _iter_profile_pids(self.profile_dir)
                self.stop()
                raise TimeoutError(
                    "等待浏览器 CDP 端点超时(已重试)。"
                    + (f"仍有 {len(alive)} 个进程占用该 Profile,请停止应用后手动结束它们。"
                       if alive else "可能是浏览器二进制启动失败,请检查 chromium 是否可正常运行。"))
        # 校验 /json/version + 建立 CDP 会话
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(f"{self.endpoint}/json/version")
            r.raise_for_status()
            info = r.json()
        ws_url = info.get("webSocketDebuggerUrl")
        if not ws_url:
            raise RuntimeError("CDP 版本信息缺少 WebSocket 地址")
        self.cdp = CDPClient(ws_url)
        await self.cdp.connect()
        # UA 覆盖:去掉 Headless 标记,降低"用户主动浏览"被站点误判为脚本的概率。
        # 目的仅是减少误判,不用于绕过验证码或风控。
        try:
            # /json/version(HTTP)返回 "User-Agent"(带连字符);CDP Browser.getVersion
            # 返回 "userAgent"。此前只读了后者,而本模块用的是前者 → 永远取不到,
            # UA 覆盖从未生效且被本 except 静默吞掉。
            raw_ua = (info.get("User-Agent") or info.get("userAgent") or "").strip()
            if raw_ua and "Headless" in raw_ua:
                await self.cdp.set_user_agent(raw_ua.replace("HeadlessChrome", "Chrome").replace("Headless", ""))
                log.info("已覆盖 UA 以去除 Headless 标记")
            else:
                log.info("未检测到 Headless UA,跳过覆盖(原 UA: %s)", raw_ua[:80])
        except Exception as exc:
            log.warning("UA 覆盖失败(将以 Headless UA 运行,更易被站点误判): %s", exc)
        self.started_at = time.time()
        log.info("隔离浏览器已启动 profile=%s endpoint 在内存中保存", self.profile_id)
        return {"ok": True, "browser": info.get("Browser", "unknown"), "profile_id": self.profile_id}

    def stop(self) -> None:
        # 优先 CDP 优雅关闭(Windows 启动器交接后父进程句柄不可靠)
        if self.cdp:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(self.cdp.close_browser())
                else:
                    loop.run_until_complete(self.cdp.close_browser())
            except Exception:
                pass
            self.cdp = None
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
        self.process = None
        self.endpoint = None
        self.started_at = None
        # 权威收尾:按 profile 清扫残留实例并释放单例锁,
        # 否则下次启动会因"移交存活实例"而超时。
        try:
            left = _reap_profile(self.profile_dir, grace_s=5.0)
            if left:
                log.info("停止时清理了 %d 个仍占用 profile 的浏览器进程", left)
        except Exception as exc:
            log.warning("停止时清扫残留进程失败(不影响主流程): %s", exc)
        _clear_singleton_files(self.profile_dir)
        log.info("隔离浏览器已停止 profile=%s", self.profile_id)

    def status(self) -> dict:
        # 以 endpoint HTTP 探活为准(Windows 启动器交接后父进程句柄不可靠)
        running = self._alive_check()
        if not running:
            # endpoint 失效则清理状态,避免残留假象
            if self.endpoint:
                self.endpoint = None
                self.cdp = None
                self.started_at = None
        return {
            "profile_id": self.profile_id,
            "binary": self.binary,
            "running": running,
            "headless": True,  # 后台固定无头;真实画面经应用端实时画面展示
            "cdp_connected": bool(self.cdp and running),
            "uptime_seconds": int(time.time() - self.started_at) if self.started_at and running else None,
            "profile_dir": str(self.profile_dir),
            "security": "无头运行;CDP 仅绑定 127.0.0.1 随机端口;endpoint 仅存内存;独立 Profile",
        }

    def _alive_check(self) -> bool:
        """endpoint HTTP 探活(同步环境用)。"""
        if not self.endpoint:
            return False
        try:
            with httpx.Client(timeout=2) as client:
                client.get(f"{self.endpoint}/json/version")
            return True
        except Exception:
            return False

    def remove_profile(self) -> dict:
        self.stop()
        if self.profile_dir.exists():
            shutil.rmtree(self.profile_dir, ignore_errors=True)
            return {"removed": str(self.profile_dir)}
        return {"removed": None}


class BrowserManager:
    """全局单会话管理(docs02:单一用户/浏览器 Profile 任务串行)。"""

    def __init__(self):
        self.session: BrowserSession | None = None
        self._lock = asyncio.Lock()

    async def start(self, binary: str | None = None, user_id: str | None = None,
                    headless: bool = False) -> dict:
        async with self._lock:
            if self.session and self.session.status()["running"]:
                st = self.session.status()
                return {"ok": True, **st, "note": "浏览器已在运行"}
            b = find_browser_binary(binary)
            if not b:
                raise ValueError("未找到本机 Chromium/Chrome;请安装后重试或在设置中指定路径")
            profile_id = "isolated-default"
            self.session = BrowserSession(profile_id, b, headless=headless)
            result = await self.session.start()
            if user_id:
                audit.log_action(user_id, "browser.start", "browser_profile", profile_id,
                                 detail=f"headless={headless}", actor="user")
            return {"ok": True, **result, **self.session.status()}

    def stop(self, user_id: str | None = None) -> dict:
        if not self.session:
            return {"ok": True, "note": "无运行中的浏览器"}
        self.session.stop()
        if user_id:
            audit.log_action(user_id, "browser.stop", "browser_profile", self.session.profile_id, actor="user")
        return {"ok": True, **self.session.status()}

    def status(self) -> dict:
        if not self.session:
            return {"running": False, "profile_id": None, "headless": True,
                    "binary": find_browser_binary(),
                    "security": "无头运行;CDP 仅绑定 127.0.0.1 随机端口;endpoint 仅存内存;独立 Profile"}
        return self.session.status()

    def session_cdp(self):
        s = self.session
        if not s or not s.cdp:
            raise ValueError("浏览器未启动或 CDP 未连接")
        return s

    def remove_profile(self, user_id: str | None = None) -> dict:
        if not self.session:
            return {"removed": None, "note": "无会话"}
        r = self.session.remove_profile()
        if user_id:
            audit.log_action(user_id, "browser.profile.remove", "browser_profile",
                             self.session.profile_id, actor="user")
        self.session = None
        return r


manager = BrowserManager()
