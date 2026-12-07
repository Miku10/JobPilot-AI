"""浏览器模块 HTTP API 注册(PRD 7.4/docs02 5.5)。

无 Cookie 输入框;用户主动触发;读取结果仅本地使用。
"""
from __future__ import annotations

import re

from fastapi import HTTPException, Request

from ..security import audit, sanitizer


def register(app, user_id_from_request, manager):
    """把浏览器路由注册到主应用。"""

    @app.get("/api/v1/browser/status")
    def browser_status(request: Request):
        return manager.status()

    @app.post("/api/v1/browser/start")
    async def browser_start(request: Request, payload: dict = None):
        uid = user_id_from_request(request)
        try:
            result = await manager.start((payload or {}).get("binary"), uid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(500, f"浏览器启动失败: {e}")
        except TimeoutError as e:
            raise HTTPException(504, str(e))
        return result

    @app.post("/api/v1/browser/stop")
    async def browser_stop(request: Request):
        uid = user_id_from_request(request)
        return manager.stop(uid)

    @app.post("/api/v1/browser/profile/remove")
    async def browser_profile_remove(request: Request):
        uid = user_id_from_request(request)
        return manager.remove_profile(uid)

    @app.get("/api/v1/browser/targets")
    async def browser_targets(request: Request):
        s = manager.session
        if not s or not s.cdp:
            raise HTTPException(400, "浏览器未启动")
        try:
            return await s.cdp.targets()
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 调用失败: {e}")

    @app.post("/api/v1/browser/navigate")
    async def browser_navigate(request: Request, payload: dict):
        """打开用户指定的链接(SSRF 校验后)。"""
        uid = user_id_from_request(request)
        url = payload.get("url") or ""
        try:
            url = sanitizer.validate_source_url(url)
        except ValueError as e:
            raise HTTPException(400, f"POLICY_BLOCKED: {e}")
        s = manager.session
        if not s or not s.cdp:
            raise HTTPException(400, "浏览器未启动")
        try:
            targets = await s.cdp.targets()
            page = next((t for t in targets if t.get("type") == "page"), None)
            if page:
                session_id = await s.cdp.attach(page["targetId"])
                result = await s.cdp.navigate(session_id, url)
            else:
                result = await s.cdp.open_tab(url)
        except (ValueError, TimeoutError, ConnectionError) as e:
            raise HTTPException(502, f"CDP 调用失败: {e}")
        audit.log_action(uid, "browser.navigate", "browser_profile", s.profile_id,
                         detail=f"url={url[:120]}", actor="user")
        return {"ok": True, "url": url, "result": result}

    @app.post("/api/v1/browser/read-page")
    async def browser_read_page(request: Request, payload: dict = None):
        """读取当前页面可见 DOM(白名单 DOM 命令)。仅本地使用,不入模型上下文。"""
        s = manager.session
        if not s or not s.cdp:
            raise HTTPException(400, "浏览器未启动")
        try:
            targets = await s.cdp.targets()
            page = next((t for t in targets if t.get("type") == "page"), None)
            if not page:
                raise HTTPException(400, "没有可读取的页面")
            session_id = await s.cdp.attach(page["targetId"])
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
