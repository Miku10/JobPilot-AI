"""浏览器模块 HTTP API 注册(PRD 7.4/docs02 5.5)。

无 Cookie 输入框;用户主动触发;读取结果仅本地使用;动作全程受 guard 约束:
- 检测到验证/风控页 → 停止自动动作,返回 425,请用户在实时画面中手动完成验证;
- 同站导航最小间隔 + 失败指数退避,不做批量抓取;
- 点击/键入前加入人类尺度停顿。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from fastapi import HTTPException, Request

from ..security import audit, sanitizer
from . import autosite, collect_policy, collector, guard
from .cdp_client import _KEY_SPECS as _KEY_SPECS_PUBLIC

log = logging.getLogger("jobpilot.browser.routes")

from fastapi.responses import JSONResponse


def _err(status: int, code: str, message: str) -> JSONResponse:
    """统一错误响应结构(此前 routes 里直接用了未定义的 _err → NameError 变 500)。"""
    return JSONResponse({"error_code": code, "message": message}, status_code=status)

# 动作日志(内存环形,最近 100 条)
_ACTION_LOG: list[dict] = []
_FRAME_RESET: list = [None]  # register() 注入帧缓存清理函数

def _frame_reset() -> None:
    """浏览器启停后清掉帧缓存,避免沿用失效的 sessionId。"""
    if _FRAME_RESET[0]:
        _FRAME_RESET[0]()


def _log_action(kind: str, detail: dict, ok: bool, error: str | None = None) -> dict:
    entry = {"ts": time_str(), "kind": kind, "ok": ok, "detail": detail, "error": error}
    _ACTION_LOG.append(entry)
    if len(_ACTION_LOG) > 100:
        _ACTION_LOG.pop(0)
    return entry


def time_str() -> str:
    import time
    return time.strftime("%H:%M:%S")


def _verification_error(host: str, info: dict) -> HTTPException:
    return HTTPException(
        status_code=425,
        detail={
            "error_code": "NEED_USER_VERIFICATION",
            "message": "站点要求人工验证(验证码/风控)。自动操作已暂停,请在实时画面中手动完成验证后点“我已完成验证”。",
            "host": host,
            "page_url": info.get("url"),
            "page_title": info.get("title"),
            "policy": "不破解、不绕过验证码与风控(交付包 docs03;反不正当竞争法第 13 条)",
        },
    )


def register(app, user_id_from_request, manager):
    """把浏览器路由注册到主应用。"""

    @app.get("/api/v1/browser/status")
    def browser_status(request: Request):
        st = manager.status()
        st["blocked_hosts"] = guard.blocked_hosts()
        return st

    @app.post("/api/v1/browser/start")
    async def browser_start(request: Request, payload: dict = None):
        uid = user_id_from_request(request)
        p = payload or {}
        try:
            result = await manager.start(p.get("binary"), uid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(500, f"浏览器启动失败: {e}")
        except TimeoutError as e:
            raise HTTPException(504, str(e))
        _frame_reset()
        _log_action("start", {"headless": True}, True)
        return result

    @app.post("/api/v1/browser/stop")
    async def browser_stop(request: Request):
        uid = user_id_from_request(request)
        r = manager.stop(uid)
        _frame_reset()
        _log_action("stop", {}, True)
        return r

    @app.post("/api/v1/browser/profile/remove")
    async def browser_profile_remove(request: Request):
        uid = user_id_from_request(request)
        r = manager.remove_profile(uid)
        _log_action("profile.remove", {}, True)
        return r

    @app.get("/api/v1/browser/targets")
    async def browser_targets(request: Request):
        s = manager.session_cdp()
        try:
            return await s.cdp.targets()
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 调用失败: {e}")

    async def _page_session(check_guard: bool = True):
        """取 page target 并 attach;命中验证页时按策略暂停自动动作。"""
        s = manager.session_cdp()
        try:
            targets = await s.cdp.targets()
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 调用失败: {e}")
        pages = [t for t in targets if t.get("type") == "page"]
        page = next((t for t in pages if t.get("url") not in ("about:blank", "")), pages[0] if pages else None)
        if not page:
            raise HTTPException(400, "没有可操作的页面")
        session_id = await s.cdp.attach(page["targetId"])
        if check_guard:
            host = guard.host_of(page.get("url") or "")
            blocked = guard.blocked(host)
            if blocked:
                raise _verification_error(host, blocked)
            url, title = await guard.current_page_info(s.cdp, session_id)
            if guard.check_page(host, url, title):
                info = guard.blocked(host) or {"url": url, "title": title}
                _log_action("guard.block", {"host": host, "url": url[:120]}, False, "NEED_USER_VERIFICATION")
                raise _verification_error(host, info)
        return s, session_id, page

    @app.post("/api/v1/browser/navigate")
    async def browser_navigate(request: Request, payload: dict):
        """打开用户指定的链接(SSRF 校验 + 同站频控退避)。"""
        uid = user_id_from_request(request)
        url = payload.get("url") or ""
        try:
            url = sanitizer.validate_source_url(url)
        except ValueError as e:
            raise HTTPException(400, f"POLICY_BLOCKED: {e}")
        host = guard.host_of(url)
        allowed, wait = guard.nav_gate(host)
        if not allowed:
            _log_action("navigate", {"url": url}, False, f"RATE_LIMITED {wait:.1f}s")
            raise HTTPException(
                status_code=429,
                detail={
                    "error_code": "SOURCE_RATE_LIMITED",
                    "message": f"同一站点导航过于频繁,请 {wait:.1f} 秒后再试(遵循频控,不做批量抓取)。",
                    "retry_after_seconds": round(wait, 1),
                },
            )
        s = manager.session_cdp()
        try:
            targets = await s.cdp.targets()
            pages = [t for t in targets if t.get("type") == "page"]
            page = next((t for t in pages if t.get("url") not in ("about:blank", "")), pages[0] if pages else None)
            if not page:
                raise HTTPException(400, "没有可用页面")
            session_id = await s.cdp.attach(page["targetId"])
            guard.note_nav(host)
            guard.clear_dismissed(host)  # 换了页面,旧的"已确认验证"指纹作废
            result = await s.cdp.navigate_if_needed(session_id, url)
            s.cdp.invalidate_sessions()
            guard.note_success(host)
        except HTTPException:
            raise
        except (ValueError, TimeoutError, ConnectionError) as e:
            guard.note_failure(host)
            _log_action("navigate", {"url": url}, False, str(e))
            raise HTTPException(502, f"CDP 调用失败: {e}")
        audit.log_action(uid, "browser.navigate", "browser_profile", s.profile_id,
                         detail=f"url={url[:120]}", actor="user")
        _log_action("navigate", {"url": url}, True)
        return {"ok": True, "url": url, "skipped": result is None,
                "note": "页面已在目标地址,未重复导航" if result is None else "导航完成",
                "result": result}

    @app.get("/api/v1/browser/guard")
    def browser_guard_state(request: Request):
        """当前被暂停(需人工验证)的站点。"""
        return {"blocked": guard.blocked_hosts(),
                 "hint": "在实时画面中手动完成验证后,调用 /browser/guard/resolved 恢复自动操作。"}

    @app.post("/api/v1/browser/guard/resolved")
    async def browser_guard_resolve(request: Request, payload: dict = None):
        """用户声明已完成人工验证 → 恢复该站点自动操作(不跳过验证本身)。"""
        uid = user_id_from_request(request)
        host = (payload or {}).get("host") or ""
        if not host:
            s = manager.session
            if s and s.endpoint:
                targets = await s.cdp.targets()
                page = next((t for t in targets if t.get("type") == "page"), None)
                host = guard.host_of(page.get("url") if page else "")
        if not host:
            raise HTTPException(400, "未指定站点且无法从当前页面推断")
        guard.resolve(host)
        audit.log_action(uid, "browser.guard.resolved", "browser_profile", host, actor="user")
        _log_action("guard.resolved", {"host": host}, True)
        return {"ok": True, "host": host, "note": "已恢复该站点的自动操作;若站点再次要求验证,将重新暂停。"}

    @app.post("/api/v1/browser/probe")
    async def browser_probe(request: Request, payload: dict):
        """探测候选选择器是否存在/可见、中心坐标在哪(只读)。"""
        sels = (payload or {}).get("selectors") or []
        if not isinstance(sels, list) or not sels:
            raise HTTPException(400, "selectors 必须是非空数组")
        s, session_id, _ = await _page_session()
        try:
            return await s.cdp.probe(session_id, sels)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"探测失败: {e}")

    @app.post("/api/v1/browser/act/click")
    async def browser_act_click(request: Request, payload: dict):
        uid = user_id_from_request(request)
        selector = (payload.get("selector") or "").strip()
        if not selector or len(selector) > 300:
            raise HTTPException(400, "selector 必填(≤300 字符)")
        s, session_id, page = await _page_session()
        try:
            await guard.human_pause()
            r = await s.cdp.click(session_id, selector)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("click", {"selector": selector, "page": page.get("url")}, False, str(e))
            raise HTTPException(502, f"CDP 点击失败: {e}")
        _log_action("click", {"selector": selector, "page": page.get("url"),
                              "clicked": r.get("clicked")}, bool(r.get("ok")), r.get("error"))
        audit.log_action(uid, "browser.act.click", "browser_profile", s.profile_id,
                         detail=f"selector={selector[:100]}", actor="user")
        return {"ok": bool(r.get("ok")), **r}

    @app.post("/api/v1/browser/act/type")
    async def browser_act_type(request: Request, payload: dict):
        uid = user_id_from_request(request)
        selector = (payload.get("selector") or "").strip()
        text = payload.get("text") or ""
        if not selector or len(selector) > 300:
            raise HTTPException(400, "selector 必填(≤300 字符)")
        if len(text) > 2000:
            raise HTTPException(400, "text 过长(≤2000)")
        s, session_id, page = await _page_session()
        try:
            await guard.human_pause()
            r = await s.cdp.type_text(session_id, selector, text)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("type", {"selector": selector}, False, str(e))
            raise HTTPException(502, f"CDP 输入失败: {e}")
        _log_action("type", {"selector": selector, "page": page.get("url"),
                             "length": len(text)}, bool(r.get("ok")), r.get("error"))
        audit.log_action(uid, "browser.act.type", "browser_profile", s.profile_id,
                         detail=f"selector={selector[:100]}", actor="user")
        return {"ok": bool(r.get("ok")), **r}

    @app.post("/api/v1/browser/act/read")
    async def browser_act_read(request: Request, payload: dict):
        selector = (payload.get("selector") or "").strip() or "body"
        s, session_id, page = await _page_session()
        try:
            r = await s.cdp.read_text(session_id, selector)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("read", {"selector": selector}, False, str(e))
            raise HTTPException(502, f"CDP 读取失败: {e}")
        _log_action("read", {"selector": selector, "page": page.get("url")},
                    bool(r.get("ok")), r.get("error"))
        return {"ok": bool(r.get("ok")), "text": r.get("text", "")}

    @app.post("/api/v1/browser/read-page")
    async def browser_read_page(request: Request, payload: dict = None):
        """读取当前页面可见 DOM(白名单 DOM 命令)。仅本地使用,不入模型上下文。"""
        s, session_id, page = await _page_session()
        try:
            html = await s.cdp.outer_html(session_id, (payload or {}).get("selector") or "html")
        except HTTPException:
            raise
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 读取失败: {e}")
        title_m = re.search(r"<title[^>]*>([^<]+)</title>", html or "", re.I)
        links = []
        for m in re.finditer(r'<a[^>]*href="([^"]+)"[^>]*>([\s\S]{0,80}?)</a>', html or ""):
            text = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if text:
                links.append({"url": m.group(1), "text": text[:80]})
            if len(links) >= 60:
                break
        return {
            "page_title": title_m.group(1) if title_m else None,
            "page_url": page.get("url"),
            "links": links,
            "note": "读取结果仅保存在本地;不进入模型上下文;平台授权核验前不用于自动采集",
        }

    @app.get("/api/v1/browser/actions")
    def browser_actions(request: Request):
        return {"actions": list(reversed(_ACTION_LOG)), "total": len(_ACTION_LOG)}

    # ---- 实时画面 ----
    # 帧缓存:此前每帧要 5 次 CDP 往返(targets + attach 探活 + viewport + 截图 + 页面信息),
    # 帧率只能压在 ~900ms,登录与拖滑块时感觉"点了没反应"。
    # 现在稳态每帧只做 1 次截图:会话/视口/页面信息按帧数节流刷新,失败再回落到完整路径。
    def _clear_frame_cache() -> None:
        _frame["n"] = 0
        _frame["target_id"] = None
        _frame["session_id"] = None
        _frame["viewport"] = {}
        _frame["url"] = ""
        _frame["title"] = ""

    _frame = {"n": 0, "target_id": None, "session_id": None,
              "viewport": {}, "url": "", "title": ""}
    _FRAME_RESET[0] = _clear_frame_cache

    @app.get("/api/v1/browser/screen")
    async def browser_screen(request: Request, quality: int = 60):
        """当前页面 JPEG 截图(base64);前端轮询实现准实时画面。

        验证页不做特殊拦截:画面仍可查看,便于用户手动完成验证。
        """
        s = manager.session_cdp()
        q = min(max(quality, 30), 85)
        _frame["n"] += 1
        n = _frame["n"]
        need_scan = (n % 8 == 1) or _frame["session_id"] is None
        try:
            if need_scan:
                targets = await s.cdp.targets()
                pages = [t for t in targets if t.get("type") == "page"]
                page = next((t for t in pages if t.get("url") not in ("about:blank", "")),
                            pages[0] if pages else None)
                if not page:
                    raise HTTPException(400, "没有可截取的页面")
                if page["targetId"] != _frame["target_id"]:
                    _frame["target_id"] = page["targetId"]
                    _frame["session_id"] = None      # 换页面后旧会话作废
                if _frame["session_id"] is None:
                    _frame["session_id"] = await s.cdp.attach(page["targetId"])
                sid = _frame["session_id"]
            else:
                sid = _frame["session_id"]

            if n % 8 == 1 or not _frame["viewport"]:
                _frame["viewport"] = await s.cdp.viewport(sid)
            data = await s.cdp.screenshot(sid, quality=q)
            if n % 5 == 1:
                url, title = await guard.current_page_info(s.cdp, sid)
                _frame["url"], _frame["title"] = url, title
        except HTTPException:
            raise
        except (ValueError, TimeoutError, ConnectionError) as e:
            # 会话可能因导航/进程切换失效:清缓存,下一帧走完整路径
            _frame["session_id"] = None
            _frame["target_id"] = None
            _frame["viewport"] = {}
            raise HTTPException(502, f"截图失败: {e}")

        url, title = _frame["url"], _frame["title"]
        host = guard.host_of(url or "")
        blocked = guard.blocked(host)
        if guard.check_page(host, url, title):
            blocked = guard.blocked(host)
            _log_action("guard.block", {"host": host, "url": url[:120]}, False, "NEED_USER_VERIFICATION")
        return {"ok": True, "image": f"data:image/jpeg;base64,{data}",
                "viewport": _frame["viewport"], "page_url": url,
                "page_title": title,
                "need_verification": bool(blocked),
                "verification_hint": ("站点要求人工验证:请在画面中手动完成(可直接按住拖动),"
                                      "完成后点“我已完成验证”恢复自动操作。" if blocked else None)}

    @app.post("/api/v1/browser/screen/click")
    async def browser_screen_click(request: Request, payload: dict):
        uid = user_id_from_request(request)
        x, y = int(payload.get("x", 0)), int(payload.get("y", 0))
        if not (0 <= x <= 20000 and 0 <= y <= 20000):
            raise HTTPException(400, "坐标非法")
        # 用户在画面中的点击属于本人操作(完成人工验证正需要它),不受自动化守卫拦截
        s, session_id, page = await _page_session(check_guard=False)
        host = guard.host_of(page.get("url") or "")
        try:
            await guard.human_pause(90, 260)
            await s.cdp.mouse_event(session_id, "mousePressed", x, y)
            await s.cdp.mouse_event(session_id, "mouseReleased", x, y)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("screen.click", {"x": x, "y": y, "page": page.get("url")}, False, str(e))
            raise HTTPException(502, f"点击失败: {e}")
        _log_action("screen.click", {"x": x, "y": y, "page": page.get("url")}, True)
        audit.log_action(uid, "browser.screen.click", "browser_profile", s.profile_id,
                         detail=f"x={x},y={y} page={str(page.get('url'))[:80]}", actor="user")
        return {"ok": True}

    @app.post("/api/v1/browser/screen/scroll")
    async def browser_screen_scroll(request: Request, payload: dict):
        dy = int(payload.get("dy", 0))
        if abs(dy) > 2000:
            dy = 2000 if dy > 0 else -2000
        # 画面滚动属于用户本人浏览,不受自动化守卫拦截
        s, session_id, _ = await _page_session(check_guard=False)
        try:
            await s.cdp.send("Input.dispatchMouseEvent",
                             {"type": "mouseWheel", "x": 640, "y": 360, "deltaX": 0, "deltaY": dy},
                             session_id=session_id, timeout=8)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"滚动失败: {e}")
        _log_action("screen.scroll", {"dy": dy}, True)
        return {"ok": True}

    @app.post("/api/v1/browser/screen/drag")
    async def browser_screen_drag(request: Request, payload: dict):
        """一次完整拖动(按下→按住移动→松开)。

        用途:页面内滑块、拖拽排序等需要按住移动的控制。
        边界:只中继用户给定的起止坐标;不识别缺口、不生成拟人轨迹、不自动重试验证。
        滑动验证仍应由用户本人在画面中完成。
        """
        uid = user_id_from_request(request)
        try:
            x1, y1 = int(payload.get("x1", 0)), int(payload.get("y1", 0))
            x2, y2 = int(payload.get("x2", 0)), int(payload.get("y2", 0))
        except (TypeError, ValueError):
            raise HTTPException(400, "坐标必须为整数")
        for v in (x1, y1, x2, y2):
            if not (0 <= v <= 20000):
                raise HTTPException(400, "坐标非法")
        s, session_id, page = await _page_session(check_guard=False)
        try:
            r = await s.cdp.drag(session_id, x1, y1, x2, y2,
                                 steps=int(payload.get("steps", 14)),
                                 hold_ms=int(payload.get("hold_ms", 18)))
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("screen.drag", {"from": [x1, y1], "to": [x2, y2]}, False, str(e))
            raise HTTPException(502, f"拖动失败: {e}")
        _log_action("screen.drag", {"from": f"{x1},{y1}", "to": f"{x2},{y2}",
                                    "page": page.get("url")}, True)
        audit.log_action(uid, "browser.screen.drag", "browser_profile", s.profile_id,
                         detail=f"({x1},{y1})->({x2},{y2})", actor="user")
        return {"ok": True, **r}

    @app.post("/api/v1/browser/screen/pointer")
    async def browser_screen_pointer(request: Request, payload: dict):
        """指针事件中继(down/move/up),供画面内实时拖动使用。

        前端在 pointerdown/move/up 上直接调用,等价于把鼠标接进远端页面。
        """
        phase = (payload.get("phase") or "").strip()
        if phase not in ("down", "move", "up"):
            raise HTTPException(400, "phase 必须是 down/move/up")
        x, y = int(payload.get("x", 0)), int(payload.get("y", 0))
        if not (0 <= x <= 20000 and 0 <= y <= 20000):
            raise HTTPException(400, "坐标非法")
        s, session_id, _ = await _page_session(check_guard=False)
        try:
            await s.cdp.pointer_event(session_id, phase, x, y)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"指针事件失败: {e}")
        if phase in ("down", "up"):
            _log_action(f"screen.pointer.{phase}", {"x": x, "y": y}, True)
        return {"ok": True}

    @app.post("/api/v1/browser/screen/key")
    async def browser_screen_key(request: Request, payload: dict):
        """发送控制键(Enter/Tab/Backspace/Escape/方向键),用于登录表单。"""
        uid = user_id_from_request(request)
        key = payload.get("key") or ""
        if key not in _KEY_SPECS_PUBLIC:
            raise HTTPException(400, f"不支持的按键,允许: {', '.join(sorted(_KEY_SPECS_PUBLIC))}")
        s, session_id, _ = await _page_session(check_guard=False)
        try:
            await s.cdp.press_key(session_id, key)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"按键失败: {e}")
        _log_action("screen.key", {"key": key}, True)
        audit.log_action(uid, "browser.screen.key", "browser_profile", s.profile_id,
                         detail=f"key={key}", actor="user")
        return {"ok": True, "key": key}

    # ---- 采集会话(被动旁听页面自身发出的岗位接口) ----
    _session = {"current": None, "cdp": None, "sid": None, "handlers": {}, "page_url": ""}

    async def _body_fetcher(request_id: str) -> None:
        sess = _session.get("current")
        if not sess or not sess.active:
            return
        cdp, sid = _session.get("cdp"), _session.get("sid")
        if not cdp or not sid:
            return
        try:
            r = await cdp.send("Network.getResponseBody", {"requestId": request_id},
                               session_id=sid, timeout=12)
        except Exception as e:
            # CDP 协议错误抛的是 RuntimeError,此前只 catch 三种 → 异常逃进
            # 孤儿 task 被静默丢弃,表现为"命中了但一条也没解析"。
            sess.errors.append(f"读取响应体失败: {type(e).__name__} {e}")
            _log_action("collect.body.fail", {"req": request_id}, False, str(e)[:120])
            return
        if r.get("base64Encoded"):
            import base64
            try:
                body = base64.b64decode(r.get("body") or "").decode("utf-8", "replace")
            except Exception:
                return
        else:
            body = r.get("body") or ""
        risk = sess.risk_signal(body)
        if risk:
            sess.active = False
            sess.errors.append(risk)
            _log_action("collect.risk", {"platform": sess.platform}, False, risk[:120])
            return
        sess.ingest_body(body)

    @app.post("/api/v1/collect/start")
    async def collect_start(request: Request, payload: dict):
        """开始采集会话:此后只旁听该平台岗位接口的响应,不注入任何请求。"""
        uid = user_id_from_request(request)
        platform = (payload or {}).get("platform") or "boss"
        if platform not in collector.PLATFORMS:
            raise HTTPException(400, f"不支持的平台: {platform}")
        if _session["current"] and _session["current"].active:
            raise HTTPException(409, "已有采集会话在进行中,请先结束")
        s = manager.session_cdp()
        s, sid, page = await _page_session(check_guard=False)
        try:
            await s.cdp.send("Network.enable", {}, session_id=sid, timeout=10)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"无法开启旁听: {e}")

        sess = collector.CollectSession(platform, uid)

        pending = {}   # requestId -> url:等 loadingFinished 再取体

        def on_response(params: dict) -> None:
            rid = sess.on_response(params)
            if rid:
                pending[rid] = (params.get("response") or {}).get("url") or ""

        def on_finished(params: dict) -> None:
            rid = params.get("requestId")
            if rid not in pending:
                return
            pending.pop(rid, None)
            if not sess.active:
                return
            task = asyncio.create_task(_body_fetcher(rid))
            task.add_done_callback(
                lambda tt: sess.errors.append(f"取体任务异常: {tt.exception()}")
                if not tt.cancelled() and tt.exception() else None)

        s.cdp.on("Network.responseReceived", on_response)
        s.cdp.on("Network.loadingFinished", on_finished)
        _session.update({"current": sess, "cdp": s.cdp, "sid": sid,
                         "handlers": {"Network.responseReceived": on_response,
                                      "Network.loadingFinished": on_finished},
                         "page_url": page.get("url") or ""})
        # 关键:搜索接口在页面加载时就已经发完,若"先导航后开启"会一条都听不到
        # (实测 matched_responses=0)。开启会话时重放一次当前地址,让请求在监听状态下重新发出。
        current = page.get("url") or ""
        if current and current != "about:blank":
            try:
                await s.cdp.send("Page.navigate", {"url": current}, session_id=sid, timeout=20)
            except (ValueError, TimeoutError, ConnectionError) as e:
                log.warning("采集会话开启后的重放导航失败: %s", e)
        audit.log_action(uid, "browser.collect.start", "browser_profile", s.profile_id,
                         detail=f"platform={platform}", actor="user")
        _log_action("collect.start", {"platform": platform}, True)
        return {"ok": True, "platform": platform,
                "label": collector.PLATFORMS[platform]["label"],
                "note": "现在你在镜像里的搜索、筛选、翻页都会被动旁听;"
                        "应用不构造请求、不读 Cookie、不保存原始响应。"}

    @app.post("/api/v1/collect/auto")
    async def collect_auto(request: Request, payload: dict):
        """程序负责搜索与翻页(滚动),登录与验证码仍由人完成。

        流程:开启旁听 → 打开搜索结果页(用户自己搜索也会得到这个地址) →
        反复滚动触发无限滚动接口 → 结束旁听并入库。
        若检测到未登录或风控信号,立即停止并交还用户处理。
        """
        uid = user_id_from_request(request)
        p = payload or {}
        platform = p.get("platform") or "boss"
        keyword = str(p.get("keyword") or "").strip()[:60]
        city = str(p.get("city") or "").strip()
        pages = min(max(int(p.get("pages", collect_policy.DEFAULT_PAGES) or 2), 1), collect_policy.MAX_PAGES)
        if platform not in autosite.PLATFORM_CONFIG:
            raise HTTPException(400, f"不支持的平台: {platform}")
        if len(keyword) < 2:
            return _err(400, "BAD_PARAM", "请填写搜索关键词")
        if _session["current"]:
            raise HTTPException(409, "已有采集会话在进行中,请先结束")

        url = autosite.build_url(platform, keyword, city, 1)
        blocked = collect_policy.get_block(platform)
        if blocked:
            remain = max(1, int(blocked["until"] - time.time()))
            raise HTTPException(
                451, detail={"error_code": "PLATFORM_BLOCKED",
                             "message": f"{collector.PLATFORMS[platform]['label']} 此前返回过限制信号,"
                                        f"为避免加重限制,还需约 {remain // 60 + 1} 分钟后才允许再次采集。"
                                        f"原因:{blocked['reason']}",
                             "until": blocked["until"]})

        s = manager.session_cdp()
        s, sid, _page = await _page_session(check_guard=False)

        # 1) 先开旁听,再导航(否则页面加载时的接口请求会漏掉)
        sess = collector.CollectSession(platform, uid)
        try:
            await s.cdp.send("Network.enable", {}, session_id=sid, timeout=10)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"无法开启旁听: {e}")
        pending: dict = {}

        def on_response(params: dict) -> None:
            rid = sess.on_response(params)
            if rid:
                pending[rid] = (params.get("response") or {}).get("url") or ""

        def on_finished(params: dict) -> None:
            rid = params.get("requestId")
            if rid not in pending or not sess.active:
                return
            pending.pop(rid, None)
            task = asyncio.create_task(_body_fetcher(rid))
            task.add_done_callback(
                lambda tt: sess.errors.append(f"取体任务异常: {tt.exception()}")
                if not tt.cancelled() and tt.exception() else None)

        s.cdp.on("Network.responseReceived", on_response)
        s.cdp.on("Network.loadingFinished", on_finished)
        _session.update({"current": sess, "cdp": s.cdp, "sid": sid,
                         "handlers": {"Network.responseReceived": on_response,
                                      "Network.loadingFinished": on_finished},
                         "page_url": url})

        steps: list[dict] = []
        need_login = False
        try:
            # 2) 打开搜索结果页
            await s.cdp.send("Page.navigate", {"url": url}, session_id=sid, timeout=25)
            await asyncio.sleep(3.5)
            steps.append({"step": "navigate", "url": url})

            # 3) 登录态检测:命中登录入口即交还用户
            probe = await s.cdp.probe(sid, autosite.PLATFORM_CONFIG[platform]["login_markers"]
                                      + autosite.PLATFORM_CONFIG[platform]["cards"])
            found = {it["sel"]: it for it in probe.get("out", [])}
            logged_in = not any(found.get(m, {}).get("visible") for m in
                                autosite.PLATFORM_CONFIG[platform]["login_markers"])
            cards = found.get(autosite.PLATFORM_CONFIG[platform]["cards"][0], {}).get("total", 0)
            steps.append({"step": "probe", "logged_in": logged_in, "cards": cards,
                          "page_title": probe.get("title", "")[:60]})
            if not logged_in:
                # 未登录不再提前 return:已旁听到的岗位照样入库(实测无登录也能拿到
                # 标题/公司/城市/行业/规模,只是 salaryDesc 为空),同时告知需要登录
                need_login = True
                sess.active = False
                steps.append({"step": "need_login",
                              "note": "未登录:薪资字段为空,其余字段仍可采集"})

            # 4) 滚动触发无限滚动(实测 BOSS 无分页控件)
            for i in range(pages):
                if not sess.active:
                    steps.append({"step": "stop", "reason": "会话已停止(可能命中风控信号)"})
                    break
                await s.cdp.scroll_to(sid, (i + 1) * 1400)
                await asyncio.sleep(collect_policy.SCROLL_DELAY_SECONDS)
                steps.append({"step": f"scroll{i + 1}",
                              "matched": sess.matched, "collected": len(sess.items)})
        except (ValueError, TimeoutError, ConnectionError) as e:
            sess.errors.append(f"自动采集中断: {type(e).__name__} {e}")
        finally:
            # 封锁页检测:页面文本含"访问受限"等字样即记录,恢复前拒绝再次采集
            try:
                _r2 = await s.cdp.send("Runtime.evaluate",
                                       {"expression": "(document.body && document.body.innerText || '').slice(0, 3000)",
                                        "returnByValue": True}, session_id=sid, timeout=10)
                page_text = (_r2.get("result") or {}).get("value") or ""
                if collect_policy.text_has_block_signal(page_text):
                    sess.errors.append("检测到平台封锁页(访问受限)")
                    collect_policy.record_block(platform, "平台返回封锁页:" + page_text[:120])
            except Exception:
                pass
            # 释放旁听与会话:无论成功、未登录还是异常,都必须归还,否则后续调用 409
            for event in ("Network.responseReceived", "Network.loadingFinished"):
                h = _session.get("handlers", {}).get(event)
                if h is not None:
                    try:
                        s.cdp._event_handlers.get(event, []).remove(h)
                    except (ValueError, KeyError):
                        pass
            try:
                await s.cdp.send("Network.disable", {}, session_id=sid, timeout=8)
            except (ValueError, TimeoutError, ConnectionError):
                pass
            _session.update({"current": None, "cdp": None, "sid": None, "handlers": {}})

        sess.active = False
        result = collector.import_items(uid, sess.platform, sess.items, url)
        audit.log_action(uid, "browser.collect.auto", "browser_profile", platform,
                         detail=f"kw={keyword} city={city} pages={pages} "
                                f"collected={len(sess.items)} imported={result['imported']}",
                         actor="user")
        _log_action("collect.auto", {"platform": platform, "keyword": keyword,
                                     "imported": result["imported"]}, True)
        return {"ok": not need_login, "platform": platform, "keyword": keyword,
                "logged_in": logged_in, "need_login": need_login, "steps": steps,
                "matched_responses": sess.matched, "collected": len(sess.items),
                **result, "errors": sess.errors[-3:],
                "authorization_basis": "用户本人登录会话下的主动采集;平台协议禁止自动化访问,"
                                       "风险由用户确认承担;仅存岗位公开信息,不存凭证"}

    @app.get("/api/v1/collect/state")
    def collect_state(request: Request):
        sess = _session["current"]
        if not sess:
            blocks = {p: {"reason": v["reason"],
                          "minutes_left": max(1, int((v["until"] - time.time()) // 60))}
                      for p, v in [ (x, collect_policy.get_block(x) or {}) for x in collector.PLATFORMS ]
                      if collect_policy.get_block(x)}
            return {"active": False, "blocked": blocks}
        return {"active": sess.active, "platform": sess.platform,
                "label": collector.PLATFORMS[sess.platform]["label"],
                "matched_responses": sess.matched, "collected": len(sess.items),
                "bodies_read": sess.bodies_ok, "lists_found": sess.lists_found,
                "matched_urls": sess.matched_urls[:4],
                "sample_raw": sess.sample_raw,
                "seconds": round(time.time() - sess.started_at, 1),
                "errors": sess.errors[-3:],
                "items_preview": sess.items[:5]}

    @app.post("/api/v1/collect/stop")
    async def collect_stop(request: Request):
        """结束采集会话:停止旁听,并把已采集岗位写入本机库。"""
        uid = user_id_from_request(request)
        sess = _session["current"]
        if not sess:
            raise HTTPException(400, "没有进行中的采集会话")
        sess.active = False

        cdp, sid = _session.get("cdp"), _session.get("sid")
        for event in ("Network.responseReceived", "Network.loadingFinished"):
            handler = _session.get("handlers", {}).get(event)
            if cdp is not None and handler is not None:
                try:
                    cdp._event_handlers.get(event, []).remove(handler)
                except (ValueError, KeyError):
                    pass
        if cdp is not None and sid is not None:
            try:
                await cdp.send("Network.disable", {}, session_id=sid, timeout=8)
            except (ValueError, TimeoutError, ConnectionError) as e:
                log.debug("关闭旁听失败(会话可能已失效): %s", e)

        result = collector.import_items(uid, sess.platform, sess.items,
                                        _session.get("page_url") or "")
        # 若会话期间出现过封锁/风控信号,持久化,恢复前拒绝再次采集
        for msg in sess.errors:
            if collect_policy.text_has_block_signal(msg):
                collect_policy.record_block(sess.platform, msg)
                break
        _session.update({"current": None, "cdp": None, "sid": None, "handlers": {}})
        audit.log_action(uid, "browser.collect.stop", "browser_profile", sess.platform,
                         detail=f"collected={len(sess.items)} imported={result['imported']}",
                         actor="user")
        _log_action("collect.stop", {"platform": sess.platform,
                                     "imported": result["imported"]}, True)
        return {"ok": True, "platform": sess.platform,
                "collected": len(sess.items), **result,
                "errors": sess.errors[-3:],
                "authorization_basis": "用户本人登录会话下的主动采集;平台协议禁止自动化访问,"
                                       "风险由用户确认承担;仅存岗位公开信息,不存凭证"}

    @app.post("/api/v1/browser/screen/type")
    async def browser_screen_type(request: Request, payload: dict):
        """向画面当前聚焦输入框写入文本(真实键盘事件,支持中文)。"""
        uid = user_id_from_request(request)
        text = payload.get("text") or ""
        if len(text) > 500:
            raise HTTPException(400, "文本过长(≤500)")
        # 画面键入用于用户自己输入(登录/验证需要),不受自动化守卫拦截
        s, session_id, page = await _page_session(check_guard=False)
        host = guard.host_of(page.get("url") or "")
        try:
            await guard.human_pause(120, 360)
            r = await s.cdp.key_event(session_id, text)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("screen.type", {"length": len(text)}, False, str(e))
            raise HTTPException(502, f"输入失败: {e}")
        _log_action("screen.type", {"length": len(text), "page": page.get("url")}, True)
        audit.log_action(uid, "browser.screen.type", "browser_profile", s.profile_id,
                         detail=f"chars={len(text)}", actor="user")
        return r
