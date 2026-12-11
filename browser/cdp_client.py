"""Python CDP 最小客户端(docs02 5.1/5.4)。

- asyncio + websockets 直连本机 CDP WebSocket;
- 递增 id 的 JSON-RPC 多路复用、超时、事件分发;
- 仅暴露经审核的白名单命令;Cookie/Storage/任意 JS 注入永久禁用。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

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
    "Page.enable",              # 仅开启事件流(加载/对话框),不读取内容
    "Runtime.enable",           # 仅开启控制台/异常事件,不含 Cookie/存储
    "DOM.getDocument",
    "DOM.querySelector",
    "DOM.querySelectorAll",
    "DOM.getOuterHTML",
    "Input.dispatchMouseEvent",   # 受控:仅面板坐标点击/滚轮
    "Input.dispatchKeyEvent",     # 受控:仅面板文本字符事件
    "Input.insertText",           # 受控:一次性写入文本(比逐字符快且稳定)
    "Runtime.evaluate",           # 仅限 browser_service/routes 审核过的固定模板
    "Network.setUserAgentOverride",  # 仅覆盖 UA:让"用户主动浏览"不被误判为机器人
    # 采集会话专用:开启/关闭旁听 + 仅取命中平台岗位接口白名单的响应体
    "Network.enable",
    "Network.disable",
    "Network.getResponseBody",
}
# 永久禁用(docs02 5.4)
FORBIDDEN_PREFIXES = (
    "Network.", "Storage.", "Media.", "Emulation.",
    "Page.getCookies", "Network.getAllCookies", "Browser.getCookies",
    "DOMStorage", "IndexedDB", "Database.",
)
# 例外:虽属禁用前缀,但单独审核通过且不触及凭证/响应体
# Network.setUserAgentOverride:仅覆盖 UA(页面级),不读任何数据
# Network.enable/disable:仅开启"旁听"事件流,本身不返回内容
# Network.getResponseBody:仅在采集会话中、且 URL 命中平台岗位列表接口白名单时调用;
#   由 collector 强制过滤,不读其他响应,不落盘原始响应体,绝不读取 Cookie/请求头。
PREFIX_EXCEPTIONS = {
    "Network.setUserAgentOverride",
    "Network.enable",
    "Network.disable",
    "Network.getResponseBody",
}


# 控制键映射:仅这些固定按键可由面板触发(不开放任意键盘事件构造)
_KEY_SPECS = {
    "Enter": {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
              "nativeVirtualKeyCode": 13, "text": "\r"},
    "Tab": {"key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9,
            "nativeVirtualKeyCode": 9},
    "Backspace": {"key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8,
                  "nativeVirtualKeyCode": 8},
    "Escape": {"key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27,
               "nativeVirtualKeyCode": 27},
    "ArrowDown": {"key": "ArrowDown", "code": "ArrowDown", "windowsVirtualKeyCode": 40,
                  "nativeVirtualKeyCode": 40},
    "ArrowUp": {"key": "ArrowUp", "code": "ArrowUp", "windowsVirtualKeyCode": 38,
                "nativeVirtualKeyCode": 38},
}


def is_allowed(method: str) -> bool:
    if method not in ALLOWED_METHODS:
        return False
    if method in PREFIX_EXCEPTIONS:
        return True
    return not any(method.startswith(p) for p in FORBIDDEN_PREFIXES)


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
        self._lock = asyncio.Lock()  # 全程串行:避免并发请求在单条 WebSocket 上互相拖死
        self._sessions: dict[str, str] = {}  # targetId -> flat sessionId 缓存,避免重复 attach
        self._generation = 0   # 连接代际:旧 reader 退出不得污染新连接状态
        self._dead = False     # 当前代际连接是否已断
        self._pointer_held = False  # 画面拖动期间是否处于按下状态(决定 buttons 位掩码)
        self._user_agent = None  # 待应用到各页面会话的 UA(页面级设置)
        self._conn_lock = asyncio.Lock()  # 串行化重连,避免并发双连接

    async def connect(self) -> None:
        # 先关掉旧连接,避免泄漏;新连接没有任何 session,必须清空缓存,
        # 否则旧 sessionId 会被 Chrome 静默丢弃(表现为命令超时)。
        old = self._conn
        self._generation += 1
        gen = self._generation
        self._sessions.clear()
        self._pending.clear()
        self._pointer_held = False   # 新连接不继承按下状态,避免首个 move 带错 buttons
        conn = await websockets.connect(self._ws_url, max_size=50 * 1024 * 1024)
        self._conn = conn
        self._dead = False
        self._reader_task = asyncio.create_task(self._reader(gen, conn))
        if old is not None and old is not conn:
            try:
                await old.close()
            except Exception:
                pass
        log.info("CDP 连接建立(gen=%d)", gen)

    async def ensure_connected(self) -> None:
        """连接断裂时自动重建。并发调用串行化,保证同一时刻只有一条连接。"""
        async with self._conn_lock:
            if self._conn is None or self._dead:
                await self.connect()

    async def close(self) -> None:
        self._generation += 1  # 使旧 reader 的退出不影响后续新连接
        self._dead = True
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
            self._reader_task = None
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

    async def _reader(self, gen: int, conn) -> None:
        try:
            async for raw in conn:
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
        finally:
            # 只有当前代际的 reader 才能把连接标记为断连,避免旧连接污染新连接
            if gen == self._generation:
                self._dead = True

    async def send(self, method: str, params: dict | None = None, timeout: float = 15,
                   session_id: str | None = None) -> dict:
        """发送白名单内命令;禁用方法直接拒绝。断线时自动重连一次。"""
        if not is_allowed(method):
            raise ValueError(f"CDP 方法 {method} 不在白名单或已被禁用")
        if not self._conn or self._dead:
            await self.ensure_connected()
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

    async def set_user_agent(self, ua: str) -> None:
        """设置 UA(去掉 Headless 标记,降低正常浏览被误判为脚本的概率)。

        关键:`Network.setUserAgentOverride` 是**页面级**方法。发给浏览器级目标会返回
        -32601(wasn't found),而此前异常被 except 静默吞掉 —— 也就是"UA 已生效"是假的。
        因此只记录目标 UA,并在每次 attach 到页面会话时应用,已有会话立即补设。
        """
        self._user_agent = ua or None
        for sid in list(self._sessions.values()):
            try:
                await self.send("Network.setUserAgentOverride",
                                {"userAgent": self._user_agent}, session_id=sid, timeout=8)
            except Exception as e:
                log.warning("对已有会话设置 UA 失败: %s", e)

    async def _apply_user_agent(self, session_id: str) -> None:
        """对新建立的页面会话应用已记录的 UA。"""
        if not self._user_agent:
            return
        try:
            await self.send("Network.setUserAgentOverride",
                            {"userAgent": self._user_agent}, session_id=session_id, timeout=8)
        except Exception as e:
            log.warning("会话内设置 UA 失败(将以原始 UA 运行): %s", e)
    async def press_key(self, session_id: str, key: str) -> dict:
        """发送单个控制键(登录表单需要 Enter/Tab,输入框需要 Backspace)。"""
        spec = _KEY_SPECS.get(key)
        if not spec:
            raise ValueError(f"不支持的按键: {key}(允许 {', '.join(sorted(_KEY_SPECS))})")
        await self.send("Input.dispatchKeyEvent",
                        {"type": "keyDown", **spec}, session_id=session_id, timeout=6)
        await self.send("Input.dispatchKeyEvent",
                        {"type": "keyUp", **spec}, session_id=session_id, timeout=6)
        return {"ok": True, "key": key}

    async def close_browser(self) -> None:
        """通过 CDP 优雅关闭整个浏览器(Windows 启动器交接场景的可靠停止方式)。"""
        try:
            await self.send("Browser.close", timeout=5)
        except Exception:
            pass
        await self.close()

    async def attach(self, target_id: str) -> str:
        """附加到页面 target,返回 flat sessionId。

        缓存的 session 可能在导航/进程切换后失效(Chrome 对未知 sessionId 静默丢弃命令,
        表现为"命令超时"),因此复用前先做一次轻量探活,失效则重建。
        """
        cached = self._sessions.get(target_id)
        if cached:
            try:
                await self.send("Runtime.evaluate", {"expression": "1", "returnByValue": True},
                                session_id=cached, timeout=3)
                return cached
            except Exception:
                log.info("CDP session 失效,重新 attach target=%s", target_id)
                self._sessions.pop(target_id, None)
        r = await self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        sid = r["sessionId"]
        self._sessions[target_id] = sid
        await self._apply_user_agent(sid)   # UA 必须在页面会话内设置才有效
        return sid

    def invalidate_sessions(self) -> None:
        """导航后主动丢弃 session 缓存(导航可能使 flat session 失效)。"""
        self._sessions.clear()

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
                          button: str = "left", click_count: int = 1,
                          held: bool | None = None) -> dict:
        """真实鼠标事件(mousePressed/mouseMoved/mouseReleased/mouseWheel)。

        两个字段语义不同,混用会让点击失效:
        - `button`:本次事件涉及的物理按键。按下与**松开**都必须是 "left";
          只有"未按住任何键的移动"才是 "none"。此前 mouseReleased 被发成 "none",
          Chrome 不合成 click,表现为"点了登录按钮没反应"。
        - `buttons`:事件之后的按下位掩码(左键=1)。拖动期间必须保持 1,
          否则页面认为鼠标已松开,滑块类交互失效。
        """
        if kind == "wheel":
            return await self.send("Input.dispatchMouseEvent",
                                   {"type": "mouseWheel", "x": x, "y": y,
                                    "deltaX": 0, "deltaY": 300},
                                   session_id=session_id, timeout=8)
        if held is None:
            held = kind != "mouseReleased"
        # 按下/松开:button 恒为物理键;移动:未按下时为 "none"
        btn = button if (kind in ("mousePressed", "mouseReleased") or held) else "none"
        return await self.send("Input.dispatchMouseEvent",
                               {"type": kind, "x": x, "y": y,
                                "button": btn,
                                "buttons": 1 if (held and button == "left") else 0,
                                "clickCount": click_count,
                                "timestamp": time.time()},
                               session_id=session_id, timeout=8)

    async def pointer_event(self, session_id: str, phase: str, x: int, y: int) -> dict:
        """转发单个指针动作(down/move/up),用于把用户在画面里的拖动原样送到页面。

        只做"忠实中继",不做任何轨迹生成或自动补间:滑动验证仍由用户本人完成。
        """
        x = max(0, int(x))
        y = max(0, int(y))
        if phase == "down":
            self._pointer_held = True
            return await self.mouse_event(session_id, "mousePressed", x, y, held=True)
        if phase == "move":
            return await self.mouse_event(session_id, "mouseMoved", x, y,
                                          held=getattr(self, "_pointer_held", False))
        if phase == "up":
            held = getattr(self, "_pointer_held", False)
            self._pointer_held = False
            return await self.mouse_event(session_id, "mouseReleased", x, y, held=False,
                                          click_count=1 if held else 0)
        raise ValueError(f"未知指针阶段: {phase}")

    async def drag(self, session_id: str, x1: int, y1: int, x2: int, y2: int,
                   steps: int = 12, hold_ms: int = 18) -> dict:
        """一次完整拖动:按下 → 逐步移动(按住状态) → 松开。

        端点由用户给定,中间点只做线性插值以维持事件序列完整;
        不模拟加速度/抖动等行为特征。
        """
        steps = max(3, min(int(steps), 60))
        await self.pointer_event(session_id, "down", x1, y1)
        for i in range(1, steps + 1):
            t = i / steps
            await self.pointer_event(session_id, "move",
                                     int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t))
            await asyncio.sleep(hold_ms / 1000)
        await self.pointer_event(session_id, "up", x2, y2)
        return {"ok": True, "steps": steps, "from": [x1, y1], "to": [x2, y2]}

    async def key_event(self, session_id: str, text: str) -> dict:
        """向当前聚焦输入框写入文本:优先 Input.insertText(一次完成),
        失败时回退逐字符 char 事件。"""
        if not text:
            return {"ok": True, "chars": 0}
        try:
            await self.send("Input.insertText", {"text": text}, session_id=session_id, timeout=8)
            return {"ok": True, "chars": len(text), "mode": "insertText"}
        except Exception:
            pass
        chars = 0
        for ch in text:
            await self.send("Input.dispatchKeyEvent", {"type": "char", "text": ch},
                            session_id=session_id, timeout=5)
            chars += 1
        return {"ok": True, "chars": chars, "mode": "char_events"}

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

    _PLACEHOLDER_RE = re.compile(r"__SEL__|__TEXT__")

    def _build_eval(self, tmpl: str, **subs) -> str:
        """把参数安全嵌入固定审核模板。

        关键:单次扫描替换(而非逐个 str.replace)。顺序替换可被利用 ——
        若 selector 里含字面量 `__TEXT__`,第二次替换会改写**已转义进模板的字符串**,
        从而拼出任意 JS 表达式。这里同时拒绝参数中出现占位符本身,并限制长度。
        """
        def repl(m):
            key = m.group(0)
            if key not in subs:
                raise ValueError(f"缺少模板参数: {key}")
            val = subs[key]
            if not isinstance(val, str):
                val = str(val)
            if self._PLACEHOLDER_RE.search(val):
                raise ValueError("参数中不允许包含模板占位符")
            return json.dumps(val, ensure_ascii=False)

        return self._PLACEHOLDER_RE.sub(repl, tmpl)

    _PROBE_TMPL = (
        "(() => { const out = [];"
        " for (const sel of __SELS__) {"
        "   let nodes = [];"
        "   try { nodes = Array.from(document.querySelectorAll(sel)); } catch (e) { nodes = []; }"
        "   const vis = nodes.filter(n => {"
        "     const r = n.getBoundingClientRect();"
        "     const cs = getComputedStyle(n);"
        "     return r.width > 1 && r.height > 1 && cs.visibility !== 'hidden' && cs.display !== 'none';"
        "   });"
        "   const el = vis[0] || nodes[0] || null;"
        "   const r = el ? el.getBoundingClientRect() : null;"
        "   out.push({ sel, total: nodes.length, visible: vis.length,"
        "     x: r ? Math.round(r.x + r.width / 2) : null,"
        "     y: r ? Math.round(r.y + r.height / 2) : null,"
        "     w: r ? Math.round(r.width) : null, h: r ? Math.round(r.height) : null,"
        "     tag: el ? el.tagName : null,"
        "     ph: el ? String(el.placeholder || '').slice(0, 40) : '' });"
        " }"
        " return JSON.stringify({ url: location.href, title: document.title || '', out }); })()"
    )

    async def probe(self, session_id: str, selectors: list) -> dict:
        """探测候选选择器:是否存在、是否可见、中心坐标在哪。

        用途:让"自动搜索"不依赖我硬猜的选择器 —— 由程序自己找出页面上的搜索框与
        下一页按钮。只读,不修改页面。
        替换方式:单次 replace,值整体是 JSON 数组,不存在"先插入的内容被后续
        占位符替换改写"的注入问题(那正是 _build_eval 修过的坑)。
        """
        if not isinstance(selectors, (list, tuple)) or not selectors:
            raise ValueError("selectors 必须是非空数组")
        if len(selectors) > 40:
            raise ValueError("一次最多探测 40 个选择器")
        clean = [s for s in selectors if isinstance(s, str) and 0 < len(s) <= 200]
        if not clean:
            raise ValueError("选择器不合法")
        expr = self._PROBE_TMPL.replace("__SELS__", json.dumps(clean, ensure_ascii=False))
        r = await self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        raw = r.get("result", {}).get("value")
        try:
            return json.loads(raw) if raw else {"url": "", "title": "", "out": []}
        except json.JSONDecodeError:
            return {"url": "", "title": "", "out": []}

    async def click(self, session_id: str, selector: str) -> dict:
        """点击页面元素:固定审核模板 + 参数化 selector(Web 面板同步到网页点击)。"""
        if not isinstance(selector, str) or len(selector) > 300:
            return {"ok": False, "error": "selector 非法(必填且 ≤300 字符)"}
        expr = self._build_eval(self._CLICK_TMPL, __SEL__=selector)
        r = await self.send("Runtime.evaluate",
                            {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        return json.loads(r.get("result", {}).get("value", '{"ok":false,"error":"no result"}'))

    async def type_text(self, session_id: str, selector: str, text: str) -> dict:
        """向输入框写入文本(触发 input/change 事件)。"""
        if not isinstance(selector, str) or len(selector) > 300:
            return {"ok": False, "error": "selector 非法(必填且 ≤300 字符)"}
        if not isinstance(text, str) or len(text) > 2000:
            return {"ok": False, "error": "text 非法(≤2000 字符)"}
        expr = self._build_eval(self._TYPE_TMPL, __SEL__=selector, __TEXT__=text)
        r = await self.send("Runtime.evaluate",
                            {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        return json.loads(r.get("result", {}).get("value", '{"ok":false,"error":"no result"}'))

    async def read_text(self, session_id: str, selector: str) -> dict:
        """读取元素可见文本。"""
        if not isinstance(selector, str) or len(selector) > 300:
            return {"ok": False, "error": "selector 非法(必填且 ≤300 字符)"}
        expr = self._build_eval(self._TEXT_TMPL, __SEL__=selector)
        r = await self.send("Runtime.evaluate",
                            {"expression": expr, "returnByValue": True},
                            session_id=session_id, timeout=10)
        return json.loads(r.get("result", {}).get("value", '{"ok":false,"error":"no result"}'))
