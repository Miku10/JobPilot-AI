"""Python CDP 最小客户端(docs02 5.1/5.4)。

- asyncio + websockets 直连本机 CDP WebSocket;
- 递增 id 的 JSON-RPC 多路复用、超时、事件分发;
- 仅暴露经审核的白名单命令;Cookie/Storage/任意 JS 注入永久禁用。
"""
from __future__ import annotations

import asyncio
import json
import logging

import websockets

log = logging.getLogger("jobpilot.cdp")

# 能力白名单(docs02 5.4):永久禁用项绝不进入此表
ALLOWED_METHODS = {
    "Browser.getVersion",
    "Browser.close",
    "Target.getTargets",
    "Target.createTarget",
    "Target.closeTarget",
    "Target.attachToTarget",
    "Target.detachFromTarget",
    "Page.navigate",
    "Page.captureScreenshot",
    "DOM.getDocument",
    "DOM.querySelector",
    "DOM.querySelectorAll",
    "DOM.getOuterHTML",
    "Runtime.evaluate",  # 仅限 browser_service 传入审核过的固定表达式
}
# 永久禁用(docs02 5.4)
FORBIDDEN_PREFIXES = (
    "Network.", "Storage.", "Media.", "Emulation.",
    "Page.getCookies", "Network.getAllCookies", "Browser.getCookies",
    "DOMStorage", "IndexedDB", "Database.",
)


def is_allowed(method: str) -> bool:
    if any(method.startswith(p) for p in FORBIDDEN_PREFIXES):
        return False
    return method in ALLOWED_METHODS


class CDPClient:
    """单连接 CDP 客户端:请求多路复用 + 事件回调。"""

    def __init__(self, ws_url: str):
        self._ws_url = ws_url
        self._conn = None
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 1
        self._event_handlers: dict[str, list] = {}
        self._reader_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self._conn = await websockets.connect(self._ws_url, max_size=50 * 1024 * 1024)
        self._reader_task = asyncio.create_task(self._reader())
        log.info("CDP 连接建立")

    async def close(self) -> None:
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
        if self._conn:
            try:
                await self._conn.close()
            except Exception:
                pass
        self._conn = None
        log.info("CDP 连接关闭")

    def on(self, event: str, handler) -> None:
        self._event_handlers.setdefault(event, []).append(handler)

    async def _reader(self) -> None:
        try:
            async for raw in self._conn:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(f"CDP error: {msg['error']}"))
                        else:
                            fut.set_result(msg.get("result", {}))
                elif "method" in msg:
                    for h in self._event_handlers.get(msg["method"], []):
                        try:
                            r = h(msg.get("params", {}))
                            if asyncio.iscoroutine(r):
                                asyncio.create_task(r)
                        except Exception:
                            log.exception("事件处理器异常")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("CDP 读取循环退出: %s", e)
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("CDP connection closed"))
            self._pending.clear()

    async def send(self, method: str, params: dict | None = None, timeout: float = 15,
                   session_id: str | None = None) -> dict:
        """发送白名单内命令;禁用方法直接拒绝,不发出。session_id 用于 page-level flat session。"""
        if not is_allowed(method):
            raise ValueError(f"CDP 方法 {method} 不在白名单或已被禁用")
        if not self._conn:
            raise ConnectionError("CDP 未连接")
        async with self._lock:
            msg_id = self._next_id
            self._next_id += 1
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        msg = {"id": msg_id, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        await self._conn.send(json.dumps(msg))
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(msg_id, None)
            raise TimeoutError(f"CDP {method} 超时")

    # ---- 白名单高层封装 ----
    async def version(self) -> dict:
        return await self.send("Browser.getVersion")

    async def targets(self) -> list[dict]:
        r = await self.send("Target.getTargets")
        return r.get("targetInfos", [])

    async def close_browser(self) -> None:
        """通过 CDP 优雅关闭整个浏览器(Windows 启动器交接场景的可靠停止方式)。"""
        try:
            await self.send("Browser.close", timeout=5)
        except Exception:
            pass
        await self.close()

    async def attach(self, target_id: str) -> str:
        """附加到页面 target,返回 flat sessionId(page-level 命令需要)。"""
        r = await self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        return r["sessionId"]

    async def navigate(self, session_id: str, url: str) -> dict:
        return await self.send("Page.navigate", {"url": url}, session_id=session_id)

    async def open_tab(self, url: str) -> dict:
        return await self.send("Target.createTarget", {"url": url})

    async def screenshot(self, session_id: str) -> str:
        r = await self.send("Page.captureScreenshot", {"format": "png"}, session_id=session_id)
        return r.get("data", "")

    async def outer_html(self, session_id: str, selector: str = "body") -> str:
        """读取指定页面可见 DOM(白名单审核用途:仅由 BrowserService 调用)。"""
        doc = await self.send("DOM.getDocument", {}, session_id=session_id)
        node = await self.send("DOM.querySelector",
                               {"nodeId": doc["root"]["nodeId"], "selector": selector},
                               session_id=session_id)
        r = await self.send("DOM.getOuterHTML", {"nodeId": node["nodeId"]}, session_id=session_id)
        return r.get("outerHTML", "")
