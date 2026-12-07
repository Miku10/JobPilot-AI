"""浏览器模块 HTTP API 注册(PRD 7.4/docs02 5.5)。

无 Cookie 输入框;用户主动触发;读取结果仅本地使用。
Web 面板动作(点击/输入/读取)同步到 CDP 页面,固定审核模板 + 参数化 selector,
不执行用户提供的任意 JS;每次动作写动作日志与审计。
"""
from __future__ import annotations

import re
import time

from fastapi import HTTPException, Request

from ..security import audit, sanitizer

# 动作日志(内存环形,最近 100 条;含页面动作轨迹)
_ACTION_LOG: list[dict] = []


def _log_action(kind: str, detail: dict, ok: bool, error: str | None = None) -> dict:
    entry = {"ts": time.strftime("%H:%M:%S"), "kind": kind, "ok": ok,
             "detail": detail, "error": error}
    _ACTION_LOG.append(entry)
    if len(_ACTION_LOG) > 100:
        _ACTION_LOG.pop(0)
    return entry


def register(app, user_id_from_request, manager):
    """把浏览器路由注册到主应用。"""

    @app.get("/api/v1/browser/status")
    def browser_status(request: Request):
        return manager.status()

    @app.post("/api/v1/browser/start")
    async def browser_start(request: Request, payload: dict = None):
        uid = user_id_from_request(request)
        p = payload or {}
        try:
            result = await manager.start(p.get("binary"), uid, headless=bool(p.get("headless")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(500, f"浏览器启动失败: {e}")
        except TimeoutError as e:
            raise HTTPException(504, str(e))
        _log_action("start", {"headless": bool(p.get("headless"))}, True)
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

    async def _page_session():
        """取第一个 page target 并 attach,返回 (session, session_id, page)。"""
        s = manager.session_cdp()
        try:
            targets = await s.cdp.targets()
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 调用失败: {e}")
        page = next((t for t in targets if t.get("type") == "page"), None)
        if not page:
            raise HTTPException(400, "没有可操作的页面")
        session_id = await s.cdp.attach(page["targetId"])
        return s, session_id, page

    @app.post("/api/v1/browser/navigate")
    async def browser_navigate(request: Request, payload: dict):
        """打开用户指定的链接(SSRF 校验后)。"""
        uid = user_id_from_request(request)
        url = payload.get("url") or ""
        try:
            url = sanitizer.validate_source_url(url)
        except ValueError as e:
            raise HTTPException(400, f"POLICY_BLOCKED: {e}")
        s, session_id, page = await _page_session()
        try:
            # 同 URL 跳过导航:避免反复导航造成的页面刷新循环(如 BOSS 直聘)
            result = await s.cdp.navigate_if_needed(session_id, url)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("navigate", {"url": url}, False, str(e))
            raise HTTPException(502, f"CDP 调用失败: {e}")
        audit.log_action(uid, "browser.navigate", "browser_profile", s.profile_id,
                         detail=f"url={url[:120]}", actor="user")
        _log_action("navigate", {"url": url}, True)
        return {"ok": True, "url": url, "skipped": result is None,
                "note": "页面已在目标地址,未重复导航" if result is None else "导航完成",
                "result": result}

    @app.post("/api/v1/browser/act/click")
    async def browser_act_click(request: Request, payload: dict):
        """Web 面板点击 -> 同步到 CDP 页面点击(固定模板,selector 参数化)。"""
        uid = user_id_from_request(request)
        selector = (payload.get("selector") or "").strip()
        if not selector or len(selector) > 300:
            raise HTTPException(400, "selector 必填(≤300 字符)")
        s, session_id, page = await _page_session()
        try:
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
        """Web 面板输入 -> 同步写入 CDP 页面输入框。"""
        uid = user_id_from_request(request)
        selector = (payload.get("selector") or "").strip()
        text = payload.get("text") or ""
        if not selector or len(selector) > 300:
            raise HTTPException(400, "selector 必填(≤300 字符)")
        if len(text) > 2000:
            raise HTTPException(400, "text 过长(≤2000)")
        s, session_id, page = await _page_session()
        try:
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
        """读取页面元素可见文本。"""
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
                links.append({"url": m.group(1), "text": text[:80], "selector": None})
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
        """动作日志(Web 面板展示"做了什么")。"""
        return {"actions": list(reversed(_ACTION_LOG)), "total": len(_ACTION_LOG)}

    # ---- 实时画面:截图轮询 + 坐标点击 + 键盘输入(应用内直视并操作远端页面) ----
    @app.get("/api/v1/browser/screen")
    async def browser_screen(request: Request, quality: int = 55):
        """当前页面 JPEG 截图(base64);前端 ~800ms 轮询实现准实时画面。"""
        s, session_id, page = await _page_session()
        try:
            vp = await s.cdp.viewport(session_id)
            data = await s.cdp.screenshot(session_id, quality=min(max(quality, 30), 85))
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"截图失败: {e}")
        return {"ok": True, "image": f"data:image/jpeg;base64,{data}",
                "viewport": vp, "page_url": page.get("url"), "page_title": page.get("title")}

    @app.post("/api/v1/browser/screen/click")
    async def browser_screen_click(request: Request, payload: dict):
        """画面坐标点击:前端把显示坐标换算为页面坐标后提交。"""
        uid = user_id_from_request(request)
        x, y = int(payload.get("x", 0)), int(payload.get("y", 0))
        if not (0 <= x <= 20000 and 0 <= y <= 20000):
            raise HTTPException(400, "坐标非法")
        s, session_id, page = await _page_session()
        try:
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
        y = int(payload.get("y", 0))
        s, session_id, _ = await _page_session()
        try:
            await s.cdp.mouse_event(session_id, "wheel", 200, 200) if y == 0 else None
            if y != 0:
                await s.cdp.scroll_to(session_id, y)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"滚动失败: {e}")
        return {"ok": True}

    @app.post("/api/v1/browser/screen/type")
    async def browser_screen_type(request: Request, payload: dict):
        """向画面当前聚焦输入框逐字符输入(真实键盘事件,支持中文)。"""
        uid = user_id_from_request(request)
        text = payload.get("text") or ""
        if len(text) > 500:
            raise HTTPException(400, "文本过长(≤500)")
        s, session_id, page = await _page_session()
        try:
            r = await s.cdp.key_event(session_id, text)
        except (ValueError, TimeoutError, ConnectionError) as e:
            _log_action("screen.type", {"length": len(text)}, False, str(e))
            raise HTTPException(502, f"输入失败: {e}")
        _log_action("screen.type", {"length": len(text), "page": page.get("url")}, True)
        audit.log_action(uid, "browser.screen.type", "browser_profile", s.profile_id,
                         detail=f"chars={len(text)}", actor="user")
        return r
