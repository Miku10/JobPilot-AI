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
    "Input.dispatchMouseEvent",   # 受控:仅面板坐标点击/滚轮
    "Input.dispatchKeyEvent",     # 受控:仅面板文本字符事件
    "Runtime.evaluate",           # 仅限 browser_service/routes 审核过的固定模板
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


def _same_url(a: str, b: str) -> bool:
    """URL 归一化比较(忽略尾部斜杠与 fragment)。"""
    from urllib.parse import urlparse

    pa, pb = urlparse(a), urlparse(b)
    if pa.netloc.replace("www.", "") != pb.netloc.replace("www.", ""):
        return False
    na, nb = (pa.path or "/").rstrip("/"), (pb.path or "/").rstrip("/")
    return na == nb and (pa.query or "") == (pb.query or "")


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
        self._sessions: dict[str, str] = {}  # targetId -> flat sessionId 缓存,避免重复 attach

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
        self._sessions.clear()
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
        """附加到页面 target,返回 flat sessionId。缓存复用,避免重复 attach 触发页面刷新。"""
        cached = self._sessions.get(target_id)
        if cached:
            return cached
        r = await self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        sid = r["sessionId"]
        self._sessions[target_id] = sid
        return sid

    async def navigate_if_needed(self, session_id: str, url: str) -> dict | None:
        """目标 URL 已在当前页时跳过导航,避免重复导航造成的页面刷新循环。"""
        cur = await self.current_url(session_id)
        if cur and _same_url(cur, url):
            return None
        return await self.send("Page.navigate", {"url": url}, session_id=session_id)

    async def navigate(self, session_id: str, url: str) -> dict:
        return await self.send("Page.navigate", {"url": url}, session_id=session_id)

    async def current_url(self, session_id: str) -> str | None:
        """读取当前页面 URL(不触发导航)。"""
        try:
            r = await self.send("Runtime.evaluate",
                                {"expression": "location.href", "returnByValue": True},
                                session_id=session_id, timeout=5)
            return r.get("result", {}).get("value")
        except Exception:
            return None

    async def open_tab(self, url: str) -> dict:
        return await self.send("Target.createTarget", {"url": url})

    async def screenshot(self, session_id: str, quality: int = 60) -> str:
        """JPEG 截图(base64),用于实时画面轮询(比 PNG 小很多)。"""
        r = await self.send("Page.captureScreenshot",
                            {"format": "jpeg", "quality": quality},
                            session_id=session_id, timeout=10)
        return r.get("data", "")

    async def mouse_event(self, session_id: str, kind: str, x: int, y: int,
                          button: str = "left", click_count: int = 1) -> dict:
        """真实鼠标事件(mousePressed/mouseReleased/mouseWheel),用于画面点击。"""
        if kind == "wheel":
            return await self.send("Input.dispatchMouseEvent",
                                   {"type": "mouseWheel", "x": x, "y": y,
                                    "deltaX": 0, "deltaY": 300},
                                   session_id=session_id, timeout=8)
        return await self.send("Input.dispatchMouseEvent",
                               {"type": kind, "x": x, "y": y, "button": button,
                                "clickCount": click_count},
                               session_id=session_id, timeout=8)

    async def key_event(self, session_id: str, text: str) -> dict:
        """真实键盘输入(逐字符 char 事件;支持中文),用于画面输入框。"""
        results = []
        for ch in text:
            r = await self.send("Input.dispatchKeyEvent",
                                {"type": "char", "text": ch},
                                session_id=session_id, timeout=5)
            results.append(r)
        return {"ok": True, "chars": len(results)}

    async def viewport(self, session_id: str) -> dict:
        """读取页面布局尺寸(用于坐标换算)。"""
        r = await self.send("Runtime.evaluate",
                            {"expression": "JSON.stringify({w:window.innerWidth,h:window.innerHeight,"
                                           "pw:document.documentElement.scrollWidth,"
                                           "ph:document.documentElement.scrollHeight,"
                                           "sy:window.scrollY})",
                             "returnByValue": True},
                            session_id=session_id, timeout=5)
        try:
            return json.loads(r.get("result", {}).get("value", "{}"))
        except json.JSONDecodeError:
            return {}

    async def scroll_to(self, session_id: str, y: int) -> dict:
        await self.send("Runtime.evaluate",
                        {"expression": f"window.scrollTo(0,{int(y)})",
                         "returnByValue": True},
                        session_id=session_id, timeout=5)
        return {"ok": True}

    async def outer_html(self, session_id: str, selector: str = "body") -> str:
        """读取指定页面可见 DOM(白名单审核用途:仅由 BrowserService 调用)。"""
        doc = await self.send("DOM.getDocument", {}, session_id=session_id)
        node = await self.send("DOM.querySelector",
                               {"nodeId": doc["root"]["nodeId"], "selector": selector},
                               session_id=session_id)
        r = await self.send("DOM.getOuterHTML", {"nodeId": node["nodeId"]}, session_id=session_id)
        return r.get("outerHTML", "")

    # ---- 受控页面动作(固定模板 + 参数化 selector;不执行用户提供的任意 JS) ----
    # 模板在服务端审核固定;selector/text 仅作为数据经 JSON.stringify 注入,无注入面。
    _CLICK_TMPL = (
        "(() => { const el = document.querySelector(__SEL__);"
        " if (!el) return JSON.stringify({ok:false, error:'selector 未命中'});"
        " el.scrollIntoView({block:'center'}); el.click();"
        " return JSON.stringify({ok:true, clicked:(el.textContent||el.value||el.tagName||'').toString().slice(0,60)}); })()"
    )
    _TYPE_TMPL = (
        "(() => { const el = document.querySelector(__SEL__);"
        " if (!el) return JSON.stringify({ok:false, error:'selector 未命中'});"
        " el.focus(); el.value = __TEXT__;"
        " el.dispatchEvent(new Event('input', {bubbles:true}));"
        " el.dispatchEvent(new Event('change', {bubbles:true}));"
        " return JSON.stringify({ok:true}); })()"
    )
    _TEXT_TMPL = (
        "(() => { const el = document.querySelector(__SEL__);"
        " if (!el) return JSON.stringify({ok:false, error:'selector 未命中'});"
        " return JSON.stringify({ok:true, text:(el.innerText||'').slice(0,3000)}); })()"
    )

    def _build_eval(self, tmpl: str, **subs) -> str:
        expr = tmpl
        for k, v in subs.items():
            expr = expr.replace(k, json.dumps(v, ensure_ascii=False))
        return expr

    async def click(self, session_id: str, selector: str) -> dict:
        """点击页面元素:固定审核模板 + 参数化 selector(Web 面板同步到网页点击)。"""
        expr = self._build_eval(self._CLICK_TMPL, __SEL__=selector)
        r = await self.send("Runtime.evaluate",
                            {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        return json.loads(r.get("result", {}).get("value", '{"ok":false,"error":"no result"}'))

    async def type_text(self, session_id: str, selector: str, text: str) -> dict:
        """向输入框写入文本(触发 input/change 事件)。"""
        expr = self._build_eval(self._TYPE_TMPL, __SEL__=selector, __TEXT__=text)
        r = await self.send("Runtime.evaluate",
                            {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        return json.loads(r.get("result", {}).get("value", '{"ok":false,"error":"no result"}'))

    async def read_text(self, session_id: str, selector: str) -> dict:
        """读取元素可见文本。"""
        expr = self._build_eval(self._TEXT_TMPL, __SEL__=selector)
        r = await self.send("Runtime.evaluate",
                            {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        return json.loads(r.get("result", {}).get("value", '{"ok":false,"error":"no result"}'))
