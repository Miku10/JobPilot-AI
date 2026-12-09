"""浏览器模块 HTTP API 注册(PRD 7.4/docs02 5.5)。

无 Cookie 输入框;用户主动触发;读取结果仅本地使用;动作全程受 guard 约束:
- 检测到验证/风控页 → 停止自动动作,返回 425,请用户在实时画面中手动完成验证;
- 同站导航最小间隔 + 失败指数退避,不做批量抓取;
- 点击/键入前加入人类尺度停顿。
"""
from __future__ import annotations

import asyncio
import re

from fastapi import HTTPException, Request

from ..security import audit, sanitizer
from . import guard

# 动作日志(内存环形,最近 100 条)
_ACTION_LOG: list[dict] = []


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
        _log_action("start", {"headless": True}, True)
        return result

    @app.post("/api/v1/browser/stop")
    async def browser_stop(request: Request):
        uid = user_id_from_request(request)
        r = manager.stop(uid)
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
    @app.get("/api/v1/browser/screen")
    async def browser_screen(request: Request, quality: int = 60):
        """当前页面 JPEG 截图(base64);前端轮询实现准实时画面。

        验证页不做特殊拦截:画面仍可查看,便于用户手动完成验证。
        """
        s = manager.session_cdp()
        try:
            targets = await s.cdp.targets()
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 调用失败: {e}")
        pages = [t for t in targets if t.get("type") == "page"]
        page = next((t for t in pages if t.get("url") not in ("about:blank", "")), pages[0] if pages else None)
        if not page:
            raise HTTPException(400, "没有可截取的页面")
        try:
            session_id = await s.cdp.attach(page["targetId"])
            vp = await s.cdp.viewport(session_id)
            data = await s.cdp.screenshot(session_id, quality=min(max(quality, 30), 85))
            url, title = await guard.current_page_info(s.cdp, session_id)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"截图失败: {e}")
        host = guard.host_of(url or page.get("url") or "")
        blocked = guard.blocked(host)
        if guard.check_page(host, url, title):
            blocked = guard.blocked(host)
            _log_action("guard.block", {"host": host, "url": url[:120]}, False, "NEED_USER_VERIFICATION")
        return {"ok": True, "image": f"data:image/jpeg;base64,{data}",
                "viewport": vp, "page_url": url or page.get("url"),
                "page_title": title or page.get("title"),
                "need_verification": bool(blocked),
                "verification_hint": ("站点要求人工验证:请在画面中手动完成,然后点“我已完成验证”恢复自动操作。"
                                      if blocked else None)}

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
