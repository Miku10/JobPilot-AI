"""访问门禁。

背景:此前所有 API 均无鉴权,而服务可被启动为 `--host 0.0.0.0`。
同一局域网内任意设备因此可以:读取全部简历与联系方式、修改 AI 配置、
驱动那个隔离浏览器、以及 `confirm=DELETE` 清空数据库。

策略(尽量不打扰本机使用):
- 回环地址(127.x / ::1)直接放行 —— 本机打开应用体验不变;
- 其他来源必须携带访问令牌:浏览器走一次性令牌门(HttpOnly Cookie),
  程序化调用可用请求头 `X-JobPilot-Token`;
- 写操作额外校验 Origin/Referer 与本服务一致(CSRF 纵深);
- 例外公开项:落地页、静态资源、令牌门本身、采集桥页与 `/api/v1/capture`
  (书签从第三方 https 页面调用,已有独立的采集令牌保护,且只接受约定字段)。
"""
from __future__ import annotations

import hmac
import secrets
from urllib.parse import parse_qs, quote, urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import config

_LOOPBACK = {"127.0.0.1", "::1", ""}
_PUBLIC_PREFIX = ("/static/", "/gate", "/capture-inbox")
# /api/v1/capture 与 /capture/preview 由书签/桥页从第三方页面调用,
# 无法携带本站会话 Cookie;它们已有独立的采集令牌保护,
# 且 preview 是纯解析、不写库、只回显调用方自己提交的内容。
_PUBLIC_EXACT = {"/", "/favicon.ico", "/robots.txt", "/api/v1/capture",
                 "/api/v1/capture/preview"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

GATE_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>JobPilot AI · 访问验证</title>
<style>
 body{font-family:system-ui,"Microsoft YaHei",sans-serif;background:#f6f7fb;color:#16203a;
      margin:0;padding:48px 20px}
 .card{max-width:460px;margin:0 auto;background:#fff;border:1px solid #dfe4ee;border-radius:14px;
       padding:22px 24px;box-shadow:0 1px 2px rgba(12,18,40,.06)}
 h1{font-size:17px;margin:0 0 6px}
 p{font-size:12.5px;line-height:1.75;color:#55607a;margin:0 0 14px}
 code{background:#eef1f7;padding:1px 5px;border-radius:4px;font-size:12px;color:#33405c}
 input{width:100%;box-sizing:border-box;height:36px;padding:0 11px;border:1px solid #cfd7e6;
       border-radius:8px;font-size:13px;margin-bottom:12px}
 button{border:0;border-radius:9px;padding:9px 16px;background:#4557d8;color:#fff;
        font-size:13px;font-weight:700;cursor:pointer}
 .err{color:#b3261e;font-size:12.5px;margin:-4px 0 12px}
 .hint{font-size:11.5px;color:#6b7590;line-height:1.7;margin-top:14px}
</style></head><body><div class="card">
 <h1>需要访问令牌</h1>
 <p>这不是账号密码,只是把这台设备挡在外面的门闩。令牌保存在服务端
    <code>data/access_token</code>,只在本机能读到。</p>
 {error}
 <form method="post" action="/gate">
   <input name="token" type="password" placeholder="粘贴访问令牌" autocomplete="off" autofocus>
   <button type="submit">进入应用</button>
 </form>
 <div class="hint">在本机(服务器本身)打开 <code>http://127.0.0.1:8000</code> 无需令牌;
   或通过端口转发使用:<br><code>ssh -L 8000:127.0.0.1:8000 用户@服务器地址</code></div>
</div></body></html>"""


def _is_loopback(host: str) -> bool:
    return host in _LOOPBACK or host.startswith("127.")


def _is_public(path: str) -> bool:
    if path in _PUBLIC_EXACT:
        return True
    return any(path == p or path.startswith(p) for p in _PUBLIC_PREFIX)


def _origin_host(value: str) -> str:
    try:
        return (urlparse(value).netloc or "").lower()
    except ValueError:
        return ""


def install_gate(app: FastAPI) -> None:
    """挂载门禁与令牌门页面。"""

    @app.get("/gate", response_class=HTMLResponse, include_in_schema=False)
    async def gate_form(request: Request, next: str = "/app", error: str = ""):
        note = '<div class="err">令牌不正确,请重新粘贴。</div>' if error else ""
        return GATE_HTML.replace("{error}", note)

    @app.post("/gate", include_in_schema=False)
    async def gate_submit(request: Request):
        form = await request.form()
        given = str(form.get("token") or "")
        target = str(form.get("next") or "/app")
        # 只允许站内跳转,避免变成开放重定向
        if not target.startswith("/") or target.startswith("//"):
            target = "/app"
        if not secrets.compare_digest(given, config.get_or_create_access_token()):
            return RedirectResponse(f"/gate?next={quote(target)}&error=1", status_code=302)
        resp = RedirectResponse(target, status_code=302)
        # 手工拼 Set-Cookie:实测 Starlette 的 samesite 参数在该版本未写入响应头,
        # 而 SameSite=Strict 是这套"令牌门"抵御跨站请求的关键一环。
        resp.headers["set-cookie"] = (
            f"{config.SESSION_COOKIE}={given}; Max-Age={60 * 60 * 24 * 30}; "
            "Path=/; HttpOnly; SameSite=Strict"
        )
        return resp

    @app.middleware("http")
    async def access_gate(request: Request, call_next):
        client = (request.client.host if request.client else "") or ""
        path = request.url.path

        if _is_loopback(client) or _is_public(path):
            return await call_next(request)

        token = config.get_or_create_access_token()
        header_ok = hmac.compare_digest(request.headers.get("x-jobpilot-token", ""), token)
        cookie_ok = hmac.compare_digest(request.cookies.get(config.SESSION_COOKIE, ""), token)
        if not (header_ok or cookie_ok):
            if path.startswith("/api/"):
                return JSONResponse(
                    {"error_code": "UNAUTHENTICATED",
                     "message": "需要访问令牌。请在服务器本机读取 data/access_token,"
                                "并通过请求头 X-JobPilot-Token 携带;"
                                "或用浏览器访问一次以通过令牌门。"},
                    status_code=401)
            nxt = quote(path + (("?" + request.url.query) if request.url.query else ""))
            return RedirectResponse(f"/gate?next={nxt}", status_code=302)

        # 写操作 Origin 一致性校验(纵深防御)
        if request.method not in _SAFE_METHODS:
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin:
                expected = _origin_host(str(request.base_url))
                if expected and _origin_host(origin) != expected:
                    return JSONResponse(
                        {"error_code": "ORIGIN_MISMATCH",
                         "message": "请求来源与本服务不一致,已拒绝该写操作。"},
                        status_code=403)
        return await call_next(request)

    @app.get("/api/v1/access/token")
    async def access_token_view(request: Request):
        """仅服务器本机可读:给本机使用者一个查看/复制令牌的入口。"""
        client = (request.client.host if request.client else "") or ""
        if not _is_loopback(client):
            return JSONResponse(
                {"error_code": "FORBIDDEN",
                 "message": "访问令牌只能在服务器本机读取。"}, status_code=403)
        return {"token": config.get_or_create_access_token(),
                "file": str(config.ACCESS_TOKEN_PATH),
                "usage": "浏览器通过 /gate 粘贴一次即可;程序化调用请使用请求头 X-JobPilot-Token。"}
