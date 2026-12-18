"""JobPilot AI FastAPI 入口:页面路由 + REST API + SSE + 启动自检。

docs02:FastAPI 同时提供页面与 API;Jinja2 模板;SSE 推送任务事件;单实例 --workers 1。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config
from .agent import orchestrator as agent
from .browser import browser_service
from .browser.capture_inbox import CAPTURE_INBOX_HTML
from .browser.routes import register as register_browser_routes
from .db import database
from .security import audit, sanitizer
from .security.gate import install_gate
from .services import (
    career_service,
    growth_service,
    job_service,
    market_service,
    match_service,
    ats_service,
    mohrss_service,
    progress_service,
    profile_service,
    resume_service,
    resume_workshop_service,
    source_registry,
)
from .services import ai_config_service, capture_service, resume_import_service
from .worker import runner

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("jobpilot")

TEMPLATES_DIR = Path(__file__).parent / "web" / "templates"
STATIC_DIR = Path(__file__).parent / "web" / "static"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# 静态资源加内容版本参数:此前 /static/app.css 无版本,浏览器启发式缓存会让
# 前端修复"改了但用户看不到",反复被当成没修好(实测踩过)。
_VER_CACHE: dict[str, tuple[float, int, str]] = {}


def _static_version(name: str) -> str:
    path = STATIC_DIR / name
    try:
        st = path.stat()
    except OSError:
        return "0"
    hit = _VER_CACHE.get(name)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    import hashlib

    digest = hashlib.md5(f"{name}-{st.st_mtime_ns}-{st.st_size}".encode()).hexdigest()[:10]
    _VER_CACHE[name] = (st.st_mtime_ns, st.st_size, digest)
    return digest


def _static_url(name: str) -> str:
    return f"/static/{name}?v={_static_version(name)}"


templates.env.globals["static"] = _static_url

_worker: runner.Worker | None = None
_sse_queues: dict[str, set[asyncio.Queue]] = {}


def _broadcast(user_id: str, event: dict) -> None:
    for q in _sse_queues.get(user_id, set()):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _worker
    config.ensure_dirs()
    # 令牌在启动时即生成:避免"提示用户去读文件,但文件还不存在"
    config.get_or_create_access_token()
    config.get_or_create_capture_token()
    database.init_db()
    check = database.self_check()
    if not check["ok"]:
        raise RuntimeError(f"启动自检未通过: {check}")
    log.info("启动自检通过: %s", check)
    source_registry.seed_sources()
    career_service.seed_skill_taxonomy()
    from .services.demo_seed import seed_demo_user

    demo_user = seed_demo_user()
    app.state.demo_user_id = demo_user
    # 清理历史演示数据:删除 demo_seed 来源及其岗位(PRD:演示数据不作为真实机会展示)
    _conn = database.get_conn()
    _demo = _conn.execute("SELECT id FROM sources WHERE code='demo_seed'").fetchone()
    if _demo:
        _conn.execute("DELETE FROM saved_jobs WHERE job_id IN (SELECT id FROM jobs WHERE source_id=?)", (_demo["id"],))
        _conn.execute("DELETE FROM job_matches WHERE job_id IN (SELECT id FROM jobs WHERE source_id=?)", (_demo["id"],))
        _conn.execute("DELETE FROM market_observations WHERE source_id=?", (_demo["id"],))
        _conn.execute("DELETE FROM jobs WHERE source_id=?", (_demo["id"],))
        _conn.execute("DELETE FROM sources WHERE id=?", (_demo["id"],))
        _conn.commit()
        log.info("已清理历史演示数据(demo_seed 来源)")
    _worker = runner.Worker()
    await _worker.start()
    yield
    await _worker.stop()
    _worker = None
    try:
        browser_service.manager.stop()
    except Exception:
        pass


app = FastAPI(title="JobPilot AI", version="1.3.0", lifespan=lifespan)

# 访问门禁:非回环来源必须持令牌;本机使用体验不变
install_gate(app)

# SSE 广播接上业务事件:此前 _broadcast 从未被调用,通道只会发心跳
progress_service.register_listener(_broadcast)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def user_id_from_request(request: Request) -> str:
    """本地单用户模式:默认演示用户。多用户扩展点(会话/Cookie)。"""
    return getattr(app.state, "demo_user_id", "")


register_browser_routes(app, user_id_from_request, browser_service.manager)


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error_code": code, "message": message}, status_code=status)


def _http(e: Exception) -> HTTPException:
    msg = str(e)
    if "SSRF" in msg or "内网" in msg or "私网" in msg or "http/https" in msg:
        return HTTPException(400, "POLICY_BLOCKED: " + msg)
    return HTTPException(400, msg)


def _resolve_profile_id(uid: str, explicit: str | None = None) -> str | None:
    """取当前生效的求职档案 id。

    画像已经"隐形"了(用户 2026-12-14:多余):界面不再让用户创建/选择,
    这里直接向 analysis_service 要一条 —— 没有就从简历派生,派生不出来返回 None。
    显式传入的 id 仍然优先(监测任务等老调用方)。
    """
    if explicit:
        return explicit
    from .services import analysis_service

    pid, _info = analysis_service.ensure_profile(uid)
    return pid


def _enqueue_analysis(uid: str, trigger: str, job_ids: list[str] | None = None) -> None:
    """数据进来之后自动排一条完整分析(画像→匹配→差距→市场→解读)。

    不再让用户逐个点按钮;失败也不能连坐主请求(采集写入成功就是成功)。
    """
    try:
        from .services import analysis_service

        analysis_service.enqueue(uid, trigger, job_ids)
    except Exception:
        log.warning("自动分析入队失败(不影响本次写入)", exc_info=True)


# ---------------- 页面路由 ----------------
@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    return templates.TemplateResponse(request, "landing.html", {"page": "landing"})


@app.get("/app", response_class=HTMLResponse)
def app_shell(request: Request):
    uid = user_id_from_request(request)
    notifications = progress_service.list_notifications(uid, unread_only=True)
    return templates.TemplateResponse(request, "app.html", {
        "page": "dashboard", "unread_count": len(notifications),
    })


@app.get("/app/{page}", response_class=HTMLResponse)
def app_page(request: Request, page: str):
    uid = user_id_from_request(request)
    # 「AI Agent」与「监测任务」两个页面已按产品决策移除(分析改为后台自动进行)。
    # 对应后端能力保留(agent_tasks / monitor_tasks),只是不再作为页面暴露。
    if page not in ("dashboard", "jobs", "resumes", "progress", "sources", "settings",
                    "market", "career", "growth", "workshop"):
        raise HTTPException(404, "页面不存在")
    # 每次页面渲染都查一次画像列表,但模板根本不用它 —— 去掉这次多余查询
    notifications = progress_service.list_notifications(uid, unread_only=True)
    return templates.TemplateResponse(request, "app.html", {
        "page": page, "unread_count": len(notifications),
    })


# ---------------- 用户与画像 API ----------------
@app.get("/api/v1/me")
def api_me(request: Request):
    uid = user_id_from_request(request)
    row = database.get_conn().execute("SELECT id, display_name, locale, timezone FROM users WHERE id=?", (uid,)).fetchone()
    check = database.self_check()
    return {"user": dict(row) if row else None, "system": check}


@app.get("/api/v1/career-profiles")
def api_profiles(request: Request):
    return profile_service.list_profiles(user_id_from_request(request))


@app.get("/api/v1/career-profiles/draft")
def api_profile_draft(request: Request):
    """画像草稿:内容取自最近一次简历解析,用户只需确认/修改,不必重填。"""
    return profile_service.draft_from_resume(user_id_from_request(request))


@app.get("/api/v1/resume/suggestions")
def api_resume_suggestions(request: Request):
    """自动填充建议(技能、证书、城市、薪资、学历)。"""
    return resume_import_service.resume_suggestions(user_id_from_request(request))


@app.post("/api/v1/career/skills/import-from-resume")
async def api_import_skills_from_resume(request: Request, payload: dict = None):
    try:
        return resume_import_service.import_skills_from_resume(
            user_id_from_request(request), (payload or {}).get("resume_version_id"))
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/resume/facts/import-from-resume")
async def api_import_facts_from_resume(request: Request, payload: dict = None):
    try:
        return resume_import_service.import_facts_from_resume(
            user_id_from_request(request), (payload or {}).get("resume_version_id"))
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/career-profiles")
async def api_create_profile(request: Request, payload: dict):
    try:
        return profile_service.create_profile(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.patch("/api/v1/career-profiles/{profile_id}")
async def api_update_profile(request: Request, profile_id: str, payload: dict):
    try:
        return profile_service.update_profile(profile_id, user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.delete("/api/v1/career-profiles/{profile_id}")
def api_delete_profile(request: Request, profile_id: str):
    try:
        return profile_service.delete_profile(profile_id, user_id_from_request(request))
    except ValueError as e:
        raise _http(e)


# ---------------- 简历 API ----------------
@app.post("/api/v1/resumes")
async def api_upload_resume(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(""),
    profile_type: str = Form("white_collar"),
):
    uid = user_id_from_request(request)
    data = await file.read()
    try:
        from pathlib import Path as _P
        ext = _P(file.filename or "").suffix.lower()
        sanitizer.validate_resume_upload(file.filename or "", None, len(data))
        result = resume_service.create_resume(uid, name or file.filename or "简历", profile_type, ext, data)
    except ValueError as e:
        raise _http(e)
    runner.enqueue("resume_parse", {"version_id": result["version_id"]},
                   idempotency_key=f"resume_parse:{result['version_id']}")
    audit.log_action(uid, "resume.upload", "resume", result["resume_id"], actor="user")
    return result


@app.get("/api/v1/resumes")
def api_list_resumes(request: Request):
    uid = user_id_from_request(request)
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT r.id, r.name, r.profile_type, r.created_at, rv.parse_status, rv.confidence_summary,"
        " rv.parsed_json, rv.id AS version_id, rv.file_relative_path"
        " FROM resumes r LEFT JOIN resume_versions rv ON rv.id=r.current_version_id"
        " WHERE r.user_id=? ORDER BY r.created_at DESC",
        (uid,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        parsed = json.loads(d.pop("parsed_json") or "{}")
        fields = parsed.get("fields", {})
        # 敏感字段默认遮蔽展示(PRD 5.2):必须替换原值,
        # 否则明文仍随列表外泄(此前只是"旁边加一个 masked 字段")。
        for k, v in fields.items():
            if k in ("phone", "email") and isinstance(v.get("value"), str):
                v["value_masked"] = sanitizer.mask_sensitive(v["value"])
                v["value"] = v["value_masked"]
                v["masked"] = True
            # 技能/证书:历史数据里存过一整串拼接值(单行修正框把数组压成了字符串),
            # 这里读出时拆回列表,否则界面上是一个巨大的"技能"。
            if k in ("skills", "certificates") and v.get("value") not in (None, "", [], {}):
                v["value"] = resume_service.normalize_skills(v["value"])
        d["fields"] = fields
        d["needs_review_keys"] = parsed.get("needs_review_keys", [])
        out.append(d)
    return out


@app.delete("/api/v1/resumes/{resume_id}")
def api_delete_resume(resume_id: str, request: Request):
    """删除一份简历及其解析版本与磁盘文件。

    已确认的职业事实**不随之删除**:它们经用户逐条确认,独立于简历存在,
    删简历不该静默丢掉用户确认过的数据(返回里明确说明)。
    """
    uid = user_id_from_request(request)
    conn = database.get_conn()
    row = conn.execute("SELECT id, name FROM resumes WHERE id=? AND user_id=?",
                       (resume_id, uid)).fetchone()
    if not row:
        return _err(404, "NOT_FOUND", "简历不存在或不属于当前用户")

    version_rows = conn.execute(
        "SELECT id, file_relative_path FROM resume_versions WHERE resume_id=?",
        (resume_id,)).fetchall()
    files_root = config.FILES_DIR.resolve()
    targets = []
    for r in version_rows:
        rel = r["file_relative_path"]
        if not rel:
            continue
        p = (config.FILES_DIR / rel).resolve()
        # 只允许删私有目录内的文件:路径来自库字段,仍做一次归属校验
        if not p.is_relative_to(files_root):
            log.warning("简历文件路径越界，跳过删除: %s", rel)
            continue
        targets.append(p)

    with database.tx(immediate=True) as tx:
        tx.execute("DELETE FROM resumes WHERE id=? AND user_id=?", (resume_id, uid))

    removed = 0
    for p in targets:
        try:
            if p.exists():
                p.unlink()
                removed += 1
        except OSError:
            log.warning("简历文件删除失败: %s", p)

    audit.log_action(uid, "resume.delete", "resume", resume_id,
                     detail=f"name={row['name']} versions={len(version_rows)} files={removed}",
                     actor="user")
    return {"ok": True, "deleted": resume_id, "versions": len(version_rows),
            "files_removed": removed,
            "note": "已确认的职业事实已保留，未随简历删除。"}


@app.get("/api/v1/resumes/{resume_id}/versions/{version_id}/fields/{field_key}")
def api_resume_field(request: Request, resume_id: str, version_id: str, field_key: str):
    """按需取单个字段明文(仅在用户点击"修正"时调用,可审计)。"""
    uid = user_id_from_request(request)
    try:
        return resume_service.get_field_value(uid, resume_id, version_id, field_key)
    except ValueError as e:
        raise _http(e)


@app.patch("/api/v1/resumes/{resume_id}/versions/{version_id}")
async def api_confirm_field(request: Request, resume_id: str, version_id: str, payload: dict):
    uid = user_id_from_request(request)
    try:
        return resume_service.confirm_field(
            version_id, payload["field_key"], payload["value"],
            user_id=uid, resume_id=resume_id)
    except (ValueError, KeyError) as e:
        raise _http(e)


# ---------------- 数据源与连接 API ----------------
@app.get("/api/v1/sources/ats/providers")
def api_ats_providers():
    """支持的公开招聘板类型。"""
    return ats_service.supported_providers()


@app.post("/api/v1/sources/ats/sync")
async def api_ats_sync(request: Request, payload: dict):
    """按公司 token 同步 Greenhouse / Lever / Ashby 的公开招聘板。

    请求:{ "provider": "greenhouse", "tokens": ["gitlab","stripe"], "limit": 50 }
    """
    provider = str(payload.get("provider") or "").strip().lower()
    tokens = payload.get("tokens") or []
    if isinstance(tokens, str):
        tokens = [tokens]
    tokens = [str(t).strip() for t in tokens if str(t).strip()]
    if not provider or not tokens:
        raise _http(ValueError("需要 provider 与至少一个 companies token"))
    if len(tokens) > 10:
        raise _http(ValueError("一次最多同步 10 个公司"))
    limit = max(1, min(int(payload.get("limit") or 50), 100))
    try:
        return ats_service.sync_ats(user_id_from_request(request), provider, tokens, limit=limit)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/sources")
def api_sources():
    return source_registry.list_sources()


@app.post("/api/v1/source-connections")
async def api_create_connection(request: Request, payload: dict):
    try:
        return source_registry.create_connection(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/source-connections")
def api_list_connections(request: Request):
    return source_registry.list_connections(user_id_from_request(request))


@app.post("/api/v1/source-connections/{conn_id}/revoke")
async def api_revoke_connection(request: Request, conn_id: str):
    try:
        return source_registry.revoke_connection(conn_id, user_id_from_request(request))
    except ValueError as e:
        raise _http(e)


# ---- 真实数据同步(中国公共招聘网公开数据,手动触发) ----
@app.post("/api/v1/sources/mohrss/sync")
async def api_sync_mohrss(request: Request, payload: dict = None):
    """从中国公共招聘网公开列表同步真实岗位(默认 2 页/40 条;页间休眠 1.5s)。"""
    uid = user_id_from_request(request)
    p = payload or {}
    # 类型/范围校验:非法输入应返回 400,而不是让 int() 抛异常变成 500
    try:
        pages = min(max(int(p.get("pages", 2)), 1), 10)
    except (TypeError, ValueError):
        return _err(400, "BAD_PARAM", "pages 必须是 1-10 的整数")
    keyword = str(p.get("keyword") or "").strip()[:40]
    area = str(p.get("area") or "").strip()[:20]
    try:
        # 同步实现含网络请求与页间休眠:放到线程池,避免阻塞整个事件循环
        # (此前直接 await 同步函数,同步期间 SSE/实时画面/其他 API 全部停摆)
        result = await run_in_threadpool(
            mohrss_service.sync_mohrss, uid, pages=pages, keyword=keyword, area=area)
    except ValueError as e:
        raise _http(e)
    if result.get("ok") and (result.get("imported") or result.get("updated")):
        # 同步后自动跑完整分析链(不再只跑匹配)
        _enqueue_analysis(uid, "sync")
    return result


# ---------------- 岗位 API ----------------
_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#4557d8"/>'
    '<text x="16" y="23" font-size="17" font-weight="700" text-anchor="middle"'
    ' fill="#ffffff" font-family="system-ui,sans-serif">J</text></svg>'
)


@app.get("/favicon.ico")
def favicon():
    """浏览器每次都会要 favicon;没有这个路由就会每页报一个 404。"""
    return Response(_FAVICON_SVG, media_type="image/svg+xml")


@app.get("/api/v1/jobs")
def api_jobs(
    request: Request,
    keyword: str = "",
    city: str = "",
    career_track: str = "",
    source_id: str = "",
    limit: int = Query(50, le=100),
):
    uid = user_id_from_request(request)
    rows = job_service.search_jobs(uid, {
        "keyword": keyword or None, "city": city or None, "career_track": career_track or None,
        "source_id": source_id or None, "limit": limit,
    })
    # 来源标注 + DEMO 标记(PRD 5.4/验收 4.1)
    conn = database.get_conn()
    src_names = {s["id"]: s for s in source_registry.list_sources()}
    for d in rows:
        s = src_names.get(d["source_id"])
        d["source_name"] = s["name"] if s else "未知来源"
        d["is_demo"] = bool(d.get("is_demo"))
    return rows


@app.post("/api/v1/jobs/import")
async def api_import_job(request: Request, payload: dict):
    uid = user_id_from_request(request)
    try:
        result = job_service.import_manual_job(uid, payload.get("career_profile_id") or "", payload)
    except ValueError as e:
        raise _http(e)
    # 新导入即匹配(PRD 5.8:手动导入来源采用"新导入即匹配")
    # 2026-12-14:不再只排队"匹配",而是排队完整分析链(匹配只是其中一步)
    _enqueue_analysis(uid, "manual_import", [result["job_id"]])
    return result


@app.get("/api/v1/jobs/{job_id}/keywords")
def api_job_keywords(request: Request, job_id: str):
    """JD 关键词覆盖:投递前知道差哪几个词。"""
    try:
        return job_service.job_keyword_coverage(user_id_from_request(request), job_id)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/jobs/{job_id}")
def api_job_detail(request: Request, job_id: str):
    d = job_service.get_job(job_id, user_id_from_request(request))
    if not d:
        raise HTTPException(404, "岗位不存在")
    return d


@app.post("/api/v1/jobs/{job_id}/match")
async def api_match_job(request: Request, job_id: str, payload: dict = None):
    uid = user_id_from_request(request)
    profile_id = _resolve_profile_id(uid, (payload or {}).get("career_profile_id"))
    if not profile_id:
        raise HTTPException(400, "还没有可用的求职档案:上传一份简历,系统会自动建立")
    results = match_service.match_profile_jobs(profile_id, uid, [job_id])
    return results[0] if results else {}


@app.post("/api/v1/jobs/{job_id}/save")
async def api_save_job(request: Request, job_id: str, payload: dict):
    return job_service.save_job(user_id_from_request(request), job_id, bool(payload.get("saved", True)))


@app.post("/api/v1/jobs/{job_id}/status")
async def api_job_status(request: Request, job_id: str, payload: dict):
    try:
        return job_service.mark_job_status(job_id, payload.get("status", "active"))
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/jobs/{job_id}/versions")
def api_job_versions(request: Request, job_id: str):
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT id, version_no, snapshot_json, change_summary, captured_at FROM job_versions"
        " WHERE job_id=? ORDER BY version_no DESC", (job_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["snapshot"] = json.loads(d.pop("snapshot_json") or "{}")
        out.append(d)
    return out


# ---------------- 匹配 API ----------------
@app.post("/api/v1/job-matches/{match_id}/feedback")
async def api_match_feedback(request: Request, match_id: str, payload: dict):
    try:
        return match_service.feedback_match(match_id, user_id_from_request(request),
                                            payload.get("feedback", ""), payload.get("preferred"))
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/job-matches/{match_id}")
def api_match_detail(request: Request, match_id: str):
    d = match_service.explain_match(match_id, user_id_from_request(request))
    if not d:
        raise HTTPException(404, "匹配不存在")
    return d


# ---------------- 监测任务 API ----------------
@app.get("/api/v1/monitor-tasks")
def api_list_monitors(request: Request):
    uid = user_id_from_request(request)
    conn = database.get_conn()
    rows = conn.execute("SELECT * FROM monitor_tasks WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["query"] = json.loads(d.pop("query_json") or "{}")
        d["source_ids"] = json.loads(d.pop("source_ids") or "[]")
        d["notification_policy"] = json.loads(d.pop("notification_policy") or "{}")
        out.append(d)
    return out


@app.post("/api/v1/monitor-tasks")
async def api_create_monitor(request: Request, payload: dict):
    uid = user_id_from_request(request)
    conn = database.get_conn()
    # 画像已隐形化:此前直接 payload["career_profile_id"],不带就是 500,
    # 而且 monitor_tasks 上该列 NOT NULL + 外键。改为自动派生。
    profile_id = _resolve_profile_id(uid, payload.get("career_profile_id"))
    if not profile_id:
        return _err(400, "NO_PROFILE", "还没有可用的求职档案:上传一份简历,系统会自动建立")
    # 授权检查:仅 approved_api 来源可进入自动调度(docs04 5.2)
    source_ids = payload.get("source_ids") or []
    auto_sources = []
    for sid in source_ids:
        s = conn.execute("SELECT integration_status FROM sources WHERE id=?", (sid,)).fetchone()
        if s and s["integration_status"] == "approved_api":
            auto_sources.append(sid)
    mid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO monitor_tasks (id, user_id, career_profile_id, name, source_ids, query_json,"
            " schedule_type, schedule_expression, timezone, notification_policy, status, next_run_at,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, uid, profile_id, payload.get("name") or "监测任务",
             json.dumps(source_ids), json.dumps(payload.get("query") or {}, ensure_ascii=False),
             payload.get("schedule_type", "daily"), payload.get("schedule_time", "09:00"),
             payload.get("timezone", "Asia/Shanghai"), json.dumps(payload.get("notification") or {"in_app": True}),
             "active" if auto_sources else "active", now, now, now),
        )
    note = "已创建;注意:当前来源均未获自动访问授权,任务按导入事件驱动执行" if not auto_sources else "已创建(含授权来源)"
    return {"monitor_task_id": mid, "note": note}


@app.patch("/api/v1/monitor-tasks/{monitor_id}")
async def api_update_monitor(request: Request, monitor_id: str, payload: dict):
    uid = user_id_from_request(request)
    fields = {}
    if payload.get("status") in ("active", "paused", "stopped"):
        fields["status"] = payload["status"]
    if payload.get("name"):
        fields["name"] = payload["name"]
    if not fields:
        raise HTTPException(400, "无可更新字段")
    sets = ", ".join(f"{k}=?" for k in fields)
    with database.tx(immediate=True) as tx:
        cur = tx.execute(f"UPDATE monitor_tasks SET {sets}, updated_at=? WHERE id=? AND user_id=?",
                         (list(fields.values()) + [database.utcnow(), monitor_id, uid]))
        if cur.rowcount == 0:
            raise HTTPException(404, "任务不存在")
    return {"monitor_task_id": monitor_id, **fields}


# ---------------- Agent 与审批 API ----------------
@app.post("/api/v1/agent/tasks")
async def api_create_agent_task(request: Request, payload: dict):
    try:
        return agent.create_agent_task(user_id_from_request(request), payload.get("goal", ""),
                                       payload.get("idempotency_key"))
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/agent/tasks")
def api_list_agent_tasks(request: Request):
    uid = user_id_from_request(request)
    conn = database.get_conn()
    rows = conn.execute("SELECT * FROM agent_tasks WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (uid,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["plan"] = json.loads(d.pop("plan_json") or "[]")
        d["policy"] = json.loads(d.pop("policy_check_result") or "{}")
        out.append(d)
    return out


@app.get("/api/v1/agent/tasks/{task_id}")
def api_agent_task(request: Request, task_id: str):
    uid = user_id_from_request(request)
    conn = database.get_conn()
    row = conn.execute("SELECT * FROM agent_tasks WHERE id=? AND user_id=?", (task_id, uid)).fetchone()
    if not row:
        raise HTTPException(404, "任务不存在")
    d = dict(row)
    d["plan"] = json.loads(d.pop("plan_json") or "[]")
    d["policy"] = json.loads(d.pop("policy_check_result") or "{}")
    events = [dict(e) for e in conn.execute(
        "SELECT event_type, step_name, result_summary, created_at FROM task_events WHERE task_id=? ORDER BY created_at",
        (task_id,)).fetchall()]
    d["events"] = events
    return d


@app.get("/api/v1/approvals")
def api_list_approvals(request: Request, status: str = ""):
    return agent.list_approvals(user_id_from_request(request), status or None)


@app.post("/api/v1/approvals/{approval_id}/decision")
async def api_decide_approval(request: Request, approval_id: str, payload: dict):
    try:
        return agent.decide_approval(approval_id, user_id_from_request(request),
                                     bool(payload.get("approved")), payload.get("reason"))
    except ValueError as e:
        raise _http(e)


# ---------------- 通知 API ----------------
@app.get("/api/v1/notifications")
def api_notifications(request: Request, unread_only: bool = False):
    return progress_service.list_notifications(user_id_from_request(request), unread_only)


@app.post("/api/v1/notifications/read")
async def api_read_notifications(request: Request, payload: dict = None):
    nid = (payload or {}).get("notification_id")
    return progress_service.mark_read(user_id_from_request(request), nid)


# ---------------- 求职进度 API ----------------
@app.get("/api/v1/applications")
def api_applications(request: Request, status: str = ""):
    return progress_service.list_applications(user_id_from_request(request), status or None)


@app.post("/api/v1/applications")
async def api_create_application(request: Request, payload: dict):
    try:
        return progress_service.create_application(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.patch("/api/v1/applications/{app_id}")
async def api_update_application(request: Request, app_id: str, payload: dict):
    try:
        return progress_service.update_application(app_id, user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


# ---------------- SSE 任务事件 ----------------
@app.get("/api/v1/events")
async def api_events(request: Request):
    uid = user_id_from_request(request)
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    _sse_queues.setdefault(uid, set()).add(q)

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                # 关键:浏览器同源最多 6 条连接。页面刷新/导航后必须及时退出,
                # 否则僵尸 SSE 会占满连接池,导致后续导航与请求排队("画面中断")。
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(q.get(), timeout=5)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            _sse_queues[uid].discard(q)
            if not _sse_queues[uid]:
                _sse_queues.pop(uid, None)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                      "Connection": "close"})


@app.get("/api/v1/system/status")
def api_system_status():
    return database.self_check()


# ---------------- 批量匹配 / 数据导出 / 数据删除 ----------------
@app.post("/api/v1/jobs/match-batch")
async def api_match_batch(request: Request, payload: dict):
    """对一组岗位执行匹配(供工作台/岗位页)。"""
    uid = user_id_from_request(request)
    profile_id = _resolve_profile_id(uid, payload.get("career_profile_id"))
    if not profile_id:
        return []
    try:
        return match_service.match_profile_jobs(profile_id, uid, payload.get("job_ids"))
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/export/me")
def api_export_me(request: Request):
    """导出用户数据(JSON):画像、岗位、匹配、投递、通知、审计。"""
    uid = user_id_from_request(request)
    conn = database.get_conn()
    tables = {
        "career_profiles": "SELECT * FROM career_profiles WHERE user_id=?",
        "resumes": "SELECT id, name, profile_type, created_at FROM resumes WHERE user_id=?",
        "jobs": ("SELECT j.* FROM jobs j LEFT JOIN sources s ON s.id=j.source_id"
                 " WHERE j.user_id=? OR s.code IN ('manual','mohrss_public')"),
        "applications": "SELECT * FROM applications WHERE user_id=?",
        "notifications": "SELECT * FROM notifications WHERE user_id=?",
        "agent_tasks": "SELECT * FROM agent_tasks WHERE user_id=?",
        "consents": "SELECT * FROM consents WHERE user_id=?",
    }
    export = {"exported_at": database.utcnow(), "user_id": uid}
    for name, sql in tables.items():
        rows = [dict(r) for r in conn.execute(sql, (uid,)).fetchall()]
        export[name] = rows
    audit.log_action(uid, "data.export", "user", uid, actor="user")
    return export


@app.post("/api/v1/data/delete-all")
async def api_delete_all(request: Request, payload: dict):
    """L3 高风险动作:删除全部业务数据(二次确认,confirm=DELETE)。

    保留:数据源目录(sources)、技能词典(skill_taxonomy)、AI 配置(ai_config)。
    同时清空附件目录(简历/证书/导出文件),避免数据库与文件不一致。
    """
    uid = user_id_from_request(request)
    if payload.get("confirm") != "DELETE":
        return _err(400, "APPROVAL_REQUIRED", "删除需要 confirm=DELETE 二次确认")
    conn = database.get_conn()
    # 先写"即将删除"的审计:该记录同时进入 data/audit/*.jsonl 台账文件,
    # 因此即使本次操作清空了 audit_logs 表,证据链依然存在(此前是"删完再记",
    # 且记录落在被删的表里,等于自毁痕迹)。
    audit.log_action(uid, "data.delete_all.begin", "user", uid,
                     result="approved", actor="user",
                     detail="二次确认通过,准备清空全部业务数据与附件")
    # 先子表后父表,避免外键残留
    business_tables = (
        # V1.3 简历工坊
        "resume_draft_claims", "resume_fact_links", "resume_draft_versions", "resume_facts",
        # V1.3 成长与竞争力
        "growth_milestones", "growth_plans", "career_gap_analyses",
        "skill_evidence", "candidate_skills", "learning_resources",
        # V1.3 市场
        "role_skill_demand", "market_observations",
        # V1.2 业务
        "job_matches", "saved_jobs", "job_versions", "agent_tasks", "approvals",
        "task_events", "background_tasks", "monitor_tasks", "notifications",
        "applications", "resume_versions", "resumes", "career_profiles",
        "source_connections", "consents", "audit_logs", "jobs", "users",
    )
    for t in business_tables:  # 表名必须来自常量且为合法标识符(纵深防御)
        if not t.replace("_", "").isalnum():
            return _err(500, "INTERNAL", f"非法表名: {t}")
    deleted = {}
    with database.tx(immediate=True) as tx:
        for table in business_tables:
            cur = tx.execute(f"DELETE FROM {table}")
            deleted[table] = cur.rowcount
    # users 被清空后必须立即重建默认用户,否则后续所有带
    # REFERENCES users(id) 的写入都会外键失败(此前要等到重启才恢复)。
    new_uid = seed_demo_user()
    app.state.demo_user_id = new_uid
    # 附件目录清空(保留目录结构)
    files_removed = 0
    for sub in (config.FILES_RESUMES, config.FILES_CERTIFICATES, config.FILES_EXPORTS):
        if sub.exists():
            for p in sub.rglob("*"):
                if p.is_file():
                    try:
                        p.unlink()
                        files_removed += 1
                    except OSError:
                        pass
            for d in sorted((x for x in sub.rglob("*") if x.is_dir()), key=lambda x: -len(str(x))):
                try:
                    d.rmdir()
                except OSError:
                    pass
    audit.log_action(new_uid, "data.delete_all", "user", new_uid, result="deleted", actor="user",
                     detail=f"tables={ {k: v for k, v in deleted.items() if v} } files_removed={files_removed}")
    return {"message": "本地业务数据与附件已清空(数据源目录、技能词典、AI 配置保留)",
            "deleted": deleted, "files_removed": files_removed}


# ================= V1.3 增量 API(docs07 第三节) =================

# ---- 市场洞察 ----
@app.post("/api/v1/capture/api")
async def api_capture_api(request: Request):
    """接收浏览器插件旁听到的结构化岗位记录。

    与 /capture 的区别:这里收的是页面**自己收到**的接口数据(明文薪资、公司、城市),
    不依赖 DOM 类名,也不受字体混淆影响。令牌校验与字段白名单同 /capture。
    明确不接受:Cookie、请求头、招聘者身份字段。
    """
    from .browser import collector
    from .services import capture_service

    uid = user_id_from_request(request)
    try:
        payload = json.loads((await request.body()).decode("utf-8", "replace") or "{}")
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
    except (ValueError, UnicodeDecodeError) as e:
        return _err(400, "BAD_JSON", str(e))
    if not hmac.compare_digest(str(payload.get("token") or ""),
                               config.get_or_create_capture_token()):
        _log_action("capture.api.denied", {}, False, "INVALID_TOKEN")
        return _err(401, "INVALID_TOKEN", "采集令牌无效")

    platform = str(payload.get("platform") or "boss").strip().lower()[:20]
    if platform not in collector.PLATFORMS:
        return _err(400, "BAD_PARAM", f"不支持的平台: {platform}")
    records = payload.get("records")
    if not isinstance(records, list) or not records:
        return _err(400, "BAD_PARAM", "records 必须是非空数组")
    if len(records) > 200:
        return _err(400, "BAD_PARAM", "单次最多 200 条")

    items = []
    for raw in records:
        if isinstance(raw, dict):
            rec = collector.normalize(platform, raw)
            if rec:
                items.append(rec)
    if not items:
        return _err(400, "NO_FIELDS", "记录里没有可识别的岗位字段")

    site_name = str(payload.get("site_name") or "").strip()[:40]
    page_url = str(payload.get("page_url") or "")[:500] or None
    result = collector.import_items(uid, platform, items, page_url or "")
    _enqueue_analysis(uid, "extension")
    audit.log_action(uid, "capture.api", "jobs", platform,
                     detail=f"records={len(items)} imported={result.get('imported')}", actor="extension")
    return {"ok": True, "platform": platform, "site_name": site_name or None,
            "collected": len(items), **result,
            "authorization_basis": "用户本人登录会话下,插件旁听页面自身收到的岗位数据;"
                                   "平台侧第三方工具许可待确认,仅用于个人求职辅助,不再分发"}



@app.post("/api/v1/split")
async def api_split(request: Request):
    """把文本切成结构化条目(岗位或简历经历)。

    返回 engine 标明本次结果由谁产生:ai 或 rule。未配 Key 时走 rule 并如实标注,
    绝不把规则结果冒充 AI 结果(用户明确要求)。
    本端点只返回预览候选,**不写库**;入库由用户确认后走 /capture 或 /resume。
    """
    from .services import split_service

    uid = user_id_from_request(request)
    try:
        payload = json.loads((await request.body()).decode("utf-8", "replace") or "{}")
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
    except (ValueError, UnicodeDecodeError) as e:
        return _err(400, "BAD_JSON", str(e))

    kind = str(payload.get("kind") or "jobs").strip().lower()[:20]
    if kind not in ("jobs", "resume"):
        return _err(400, "BAD_PARAM", "kind 必须是 jobs 或 resume")
    text = str(payload.get("text") or "")
    if len(text) > 40000:
        return _err(400, "BAD_PARAM", "文本过长(上限 40000 字符)")

    try:
        result = await split_service.split(
            kind, text,
            page_title=str(payload.get("page_title") or "")[:200],
            page_url=str(payload.get("page_url") or "")[:500])
    except Exception as e:
        log.exception("分割失败")
        return _err(500, "SPLIT_FAILED", f"分割失败：{type(e).__name__}")

    audit.log_action(uid, "split.preview", "text", kind,
                     detail=f"engine={result['engine']} records={len(result['records'])}",
                     actor="user")
    return {"ok": True, "kind": kind, **result}


@app.get("/api/v1/extension/download")
# ---- 插件自报诊断:不需要用户截图,服务端就能看到拦截与字段完整性实况 ----
@app.post("/api/v1/capture/diag")
async def api_capture_diag(request: Request):
    """插件上报一次运行快照(拦截计数 + 每条记录的字段完整情况)。

    只收约定字段,不含任何页面正文/Cookie;写入 data/capture_diag.json 环形保留最近 20 条,
    便于远程定位"为什么四字段拿不到",不必再靠用户截图猜。
    """
    import time as _t

    try:
        payload = json.loads((await request.body()).decode("utf-8", "replace") or "{}")
        if not isinstance(payload, dict):
            return _err(400, "BAD_JSON", "请求体必须是 JSON 对象")
    except (ValueError, UnicodeDecodeError) as e:
        return _err(400, "BAD_JSON", str(e))
    if not hmac.compare_digest(str(payload.get("token") or ""),
                               config.get_or_create_capture_token()):
        return _err(401, "INVALID_TOKEN", "采集令牌无效")

    snap = {
        "at": database.utcnow(),
        "platform": str(payload.get("platform") or "")[:20] or None,
        "page_host": str(payload.get("page_host") or "")[:80] or None,
        "seen": payload.get("seen") if isinstance(payload.get("seen"), dict) else {},
        "buffered": int(payload.get("buffered") or 0),
        "imported": int(payload.get("imported") or 0),
        "incomplete": (payload.get("incomplete") or [])[:20],
        "fieldStats": payload.get("fieldStats") if isinstance(payload.get("fieldStats"), dict) else {},
        "harvest": payload.get("harvest") if isinstance(payload.get("harvest"), dict) else {},
    }
    path = config.DATA_DIR / "capture_diag.json"
    try:
        history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(history, list):
            history = []
    except (OSError, json.JSONDecodeError):
        history = []
    history.append(snap)
    try:
        path.write_text(json.dumps(history[-20:], ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        return {"ok": False, "error": f"写入诊断文件失败: {type(e).__name__}"}
    return {"ok": True, "kept": len(history[-20:]), "received_at": time.strftime("%H:%M:%S", _t.localtime())}


def extension_download():
    """打包浏览器插件供下载(加载已解压的扩展程序即可用)。"""
    import io
    import zipfile

    from fastapi.responses import Response

    root = STATIC_DIR.parent / "extension"
    if not root.exists():
        raise _err(404, "NOT_FOUND", "插件文件缺失")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                z.write(path, arcname=str(Path("jobpilot-extension") / path.relative_to(root)))
    data = buf.getvalue()
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="jobpilot-extension.zip"',
            "X-Files": str(sum(1 for _ in root.rglob("*") if _.is_file())),
        },
    )


@app.get("/capture-inbox", include_in_schema=False)
async def capture_inbox():
    """采集桥页:https 页面的书签通过它把正文投递到本地服务。

    存在理由:Chrome 禁止 https 页面向 http 地址发起 fetch(混合内容,含 127.0.0.1)。
    正文只经 postMessage 在浏览器内传递,不进 URL、不进服务日志。
    """
    return HTMLResponse(CAPTURE_INBOX_HTML)


# ---- 浏览器书签采集(用户本人点击书签,把当前页可见正文交给本机) ----
_CAPTURE_CORS = {
    "Access-Control-Allow-Origin": "*",          # 不携带凭证,允许任意 https 页面调用
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "600",
}


@app.options("/api/v1/capture")
async def api_capture_options():
    return JSONResponse(status_code=204, content=None, headers=_CAPTURE_CORS)


@app.post("/api/v1/capture")
async def api_capture(request: Request):
    """书签采集入口。

    - 请求体为 text/plain 承载的 JSON(避免浏览器预检);
    - 必须携带本机令牌;不接收 Cookie/凭证类字段;
    - 只处理用户当前查看的单页文本,不做批量抓取。
    """
    uid = user_id_from_request(request)
    raw = await request.body()
    if len(raw) > 400_000:
        return JSONResponse(status_code=413,
                            content={"error_code": "PAYLOAD_TOO_LARGE",
                                     "message": "采集内容过大,仅支持单个页面正文"},
                            headers=_CAPTURE_CORS)
    try:
        payload = json.loads(raw.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return JSONResponse(status_code=400,
                            content={"error_code": "BAD_PAYLOAD", "message": "请求体不是合法 JSON"},
                            headers=_CAPTURE_CORS)

    # 只接受约定字段,多余字段(例如有人塞 cookie)直接丢弃
    allowed = {
        "token": payload.get("token"),
        "page_url": payload.get("page_url"),
        "page_title": payload.get("page_title"),
        "text": payload.get("text"),
        "attested": payload.get("attested"),
        # 采集客户端(extension/bookmarklet/paste)与站点名称:同样受令牌保护
        "client": (payload.get("client") or "").strip()[:20] or None,
        "site_name": (payload.get("site_name") or "").strip()[:40] or None,
        # 插件在详情区读到的结构化字段(标题/公司/薪资/城市),优先于整页猜测
        "page_fields": payload.get("page_fields") if isinstance(payload.get("page_fields"), dict) else None,
        "scoped": bool(payload.get("scoped")) if payload.get("scoped") is not None else None,
        # 渠道与用户修正:同样受令牌保护,只接受约定形状
        "channel": payload.get("channel") if payload.get("channel") in (
            "bookmarklet", "paste", "field_form") else "bookmarklet",
        "overrides": _sanitize_overrides(payload.get("overrides")),
    }
    if not secrets.compare_digest(str(allowed.get("token") or ""),
                                  config.get_or_create_capture_token()):
        audit.log_action(uid, "job.capture.rejected", "capture", None,
                         detail="invalid token", actor="external-page")
        return JSONResponse(status_code=401,
                            content={"error_code": "INVALID_TOKEN",
                                     "message": "采集令牌无效:请在 JobPilot 数据连接页重新拖书签,"
                                                "或改用「采集器」粘贴页面文字"},
                            headers=_CAPTURE_CORS)
    try:
        result = capture_service.capture_job(uid, allowed)
    except ValueError as e:
        msg = str(e)
        code = "POLICY_BLOCKED" if "POLICY_BLOCKED" in msg else "CAPTURE_FAILED"
        return JSONResponse(status_code=400,
                            content={"error_code": code, "message": msg.replace("POLICY_BLOCKED: ", "")},
                            headers=_CAPTURE_CORS)
    _enqueue_analysis(uid, "paste", [result["job_id"]] if result.get("job_id") else None)
    return JSONResponse(content=result, headers=_CAPTURE_CORS)


def _sanitize_overrides(raw) -> dict:
    """只保留约定字段与长度上限,避免把任意结构写进岗位记录。"""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, limit in (("title", 120), ("company_name", 120), ("city", 40),
                       ("career_track", 16), ("salary_text", 60), ("description_text", 6000)):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()[:limit]
    return out


@app.post("/api/v1/capture/preview")
async def api_capture_preview(request: Request):
    """采集器预览:解析正文并返回可编辑字段,不写入数据库。"""
    raw = await request.body()
    if len(raw) > 400_000:
        return _err(413, "PAYLOAD_TOO_LARGE", "内容过大,仅支持单个页面正文")
    try:
        payload = json.loads(raw.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return _err(400, "BAD_PAYLOAD", "请求体不是合法 JSON")
    if not secrets.compare_digest(str(payload.get("token") or ""),
                                  config.get_or_create_capture_token()):
        return _err(401, "INVALID_TOKEN", "采集令牌无效,请刷新页面重试")
    try:
        return capture_service.preview_fields(
            payload.get("text") or "",
            payload.get("page_title") or "",
            payload.get("page_url") or "",
        )
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/capture/info")
def api_capture_info(request: Request):
    """书签安装信息:令牌、书签代码、支持站点与合规说明。

    书签端点取自**当前请求的 Host**,因此从 VM/局域网访问时书签指向同一地址。
    """
    app_origin = str(request.base_url).rstrip("/")
    token = config.get_or_create_capture_token()
    js = capture_service.bookmarklet_js(app_origin, token)
    return {
        "app_origin": app_origin,
        "endpoint": f"{app_origin}/api/v1/capture",
        "token": token,
        "bookmarklet": js,
        "bookmarklet_length": len(js),
        "platforms": [
            {"name": "智联招聘", "hosts": "zhaopin.com / lagou.com / liepin.com",
             "authorization": "平台许可待确认"},
            {"name": "BOSS直聘", "hosts": "zhipin.com", "authorization": "平台许可待确认"},
            {"name": "鱼泡直聘", "hosts": "yupao.com", "authorization": "平台许可待确认"},
            {"name": "中国公共招聘网", "hosts": "job.mohrss.gov.cn",
             "authorization": "官方公开信息,可同步"},
            {"name": "其他招聘页面", "hosts": "任意 http(s) 页面",
             "authorization": "记为用户浏览器采集"},
        ],
        "policy": {
            "cookie": "不读取、不上传、不保存 Cookie/LocalStorage/SessionStorage/请求头;"
                      "书签只向 JobPilot 服务地址发请求,浏览器不会附带招聘平台的会话凭证",
            "scope": "仅采集用户当前正在查看的单个页面可见文字;不做批量抓取、不遍历接口、不绕过验证码与风控",
            "trigger": "由用户本人点击书签(或粘贴文本)并确认后才提交",
            "usage": "仅用于个人求职辅助,不再分发",
        },
        "install_methods": [
            {
                "id": "collector",
                "title": "采集器(推荐,无需安装)",
                "steps": [
                    "在招聘网站岗位详情页按 Ctrl+A 全选、Ctrl+C 复制",
                    "回到本页「采集器」,把内容粘贴进文本框(可顺带填页面地址)",
                    "点「解析预览」,系统带出岗位名/公司/城市/薪资等字段",
                    "对识别不准的字段直接改,再点「确认入库」",
                ],
            },
            {
                "id": "drag",
                "title": "拖拽书签(一次安装,以后一键)",
                "steps": [
                    "先显示浏览器书签栏:按 Ctrl+Shift+B",
                    "把上方蓝色「JobPilot 采集此页」按钮**拖**到书签栏",
                    "在岗位详情页点它,确认后自动入库",
                ],
            },
            {
                "id": "manual_bookmark",
                "title": "手动新建书签(Chrome 会抹掉 javascript: 前缀,注意补回)",
                "steps": [
                    "书签栏右键 → 添加网页,名称随便填(如 JobPilot 采集)",
                    "点「复制书签代码」,粘贴到「网址/URL」栏",
                    "Chrome 会自动删掉开头的 javascript:,请手动补上,使网址以 javascript:(function(){ 开头",
                    "保存后在岗位详情页点击该书签",
                ],
            },
        ],
        "bookmarklet_note": "书签内置的服务地址为当前访问地址;换地址访问(如换机器/改端口)需重新拖一次书签。",
    }


@app.get("/api/v1/capture/history")
def api_capture_history(request: Request, limit: int = Query(20, le=50)):
    return capture_service.capture_history(user_id_from_request(request), limit)


@app.get("/api/v1/market/overview")
def api_market_overview(request: Request, persona: str = "white_collar", region: str = "",
                        window_days: int = Query(30, ge=7, le=365)):
    return market_service.market_overview(user_id_from_request(request), persona, region or None, window_days)


@app.get("/api/v1/market/skills")
def api_market_skills(request: Request, persona: str = "white_collar", region: str = "",
                      window_days: int = Query(30, ge=7, le=365), limit: int = Query(15, le=50),
                      relevant: int = 0):
    return market_service.skill_trends(user_id_from_request(request), persona, region or None,
                                       window_days, limit, bool(relevant))


@app.get("/api/v1/market/trends/{trend_id}")
def api_market_trend_detail(request: Request, trend_id: str):
    d = market_service.trend_detail(trend_id)
    if not d:
        raise HTTPException(404, "趋势不存在")
    return d


# ---- 个人竞争力 ----
@app.get("/api/v1/career/skills")
def api_career_skills(request: Request):
    return career_service.list_skills(user_id_from_request(request))


@app.post("/api/v1/career/skills")
async def api_career_skill_upsert(request: Request, payload: dict):
    try:
        return career_service.upsert_skill(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.patch("/api/v1/career/evidence/{evidence_id}/verify")
def api_verify_evidence(request: Request, evidence_id: str):
    """确认一条证据(用户确认后才算可核验);确认后竞争力分数才会变。"""
    try:
        return career_service.verify_evidence(user_id_from_request(request), evidence_id)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/career/evidence")
async def api_career_evidence(request: Request, payload: dict):
    try:
        return career_service.add_evidence(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/career/profile")
def api_career_profile(request: Request):
    return career_service.career_profile_summary(user_id_from_request(request))


@app.post("/api/v1/career/gap-analysis")
async def api_gap_analysis(request: Request, payload: dict):
    try:
        return career_service.gap_analysis(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/career/gap-analysis")
def api_gap_list(request: Request):
    return career_service.list_gap_analyses(user_id_from_request(request))


# ---- 成长计划 ----
@app.post("/api/v1/growth/plans/from-market")
async def api_growth_from_market(request: Request, payload: dict):
    """按市场技能缺口生成学习计划(草稿 -> confirm=True 保存)。"""
    try:
        return growth_service.create_plan_from_market(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/job-stats")
def api_jobs_stats(request: Request):
    """岗位计数:插件同步新数据后,前端靠它触发自动刷新与提示。"""
    conn = database.get_conn()
    uid = user_id_from_request(request)
    total = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE user_id=? AND status='active'", (uid,)).fetchone()["c"]
    today = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE user_id=? AND status='active'"
        " AND date(first_seen_at)=date('now')", (uid,)).fetchone()["c"]
    return {"total": total, "today": today}


@app.get("/api/v1/growth/plans")
def api_growth_plans(request: Request):
    return growth_service.list_plans(user_id_from_request(request))


@app.post("/api/v1/growth/plans")
async def api_growth_create(request: Request, payload: dict):
    try:
        if payload.get("from_gap_analysis_id"):
            return growth_service.create_plan_from_gap(user_id_from_request(request), {
                "gap_analysis_id": payload["from_gap_analysis_id"], "confirm": payload.get("confirm", False)})
        return growth_service.create_plan(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/growth/plans/{plan_id}/milestones")
async def api_growth_add_milestone(request: Request, plan_id: str, payload: dict):
    try:
        return growth_service.add_milestone(user_id_from_request(request), plan_id, payload)
    except ValueError as e:
        raise _http(e)


@app.patch("/api/v1/growth/milestones/{milestone_id}")
async def api_growth_update_milestone(request: Request, milestone_id: str, payload: dict):
    try:
        return growth_service.update_milestone(user_id_from_request(request), milestone_id, payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/growth/milestones/{milestone_id}/harvest-fact")
async def api_growth_harvest(request: Request, milestone_id: str, payload: dict):
    try:
        return growth_service.fact_from_milestone(user_id_from_request(request), milestone_id, payload)
    except ValueError as e:
        raise _http(e)


# ---- 简历工坊 ----
@app.get("/api/v1/resume/facts")
def api_resume_facts(request: Request, evidence_status: str = ""):
    return resume_workshop_service.list_facts(user_id_from_request(request), evidence_status or None)


@app.post("/api/v1/resume/facts")
async def api_resume_fact_add(request: Request, payload: dict):
    try:
        return resume_workshop_service.add_fact(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/resume/facts/{fact_id}/confirm")
async def api_resume_fact_confirm(request: Request, fact_id: str, payload: dict):
    try:
        return resume_workshop_service.confirm_fact(user_id_from_request(request), fact_id, payload)
    except ValueError as e:
        raise _http(e)


@app.delete("/api/v1/resume/facts/{fact_id}")
def api_resume_fact_delete(request: Request, fact_id: str):
    try:
        return resume_workshop_service.delete_fact(user_id_from_request(request), fact_id)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/resume/pipeline")
def api_resume_pipeline(request: Request):
    """工坊依赖链自检:现在卡在哪一步、下一步点哪里。"""
    return resume_workshop_service.pipeline_status(user_id_from_request(request))


@app.get("/api/v1/resume/master")
def api_resume_master(request: Request):
    """主简历(用户亲手编辑的那一份)。没有就用解析结果初始化一份。"""
    return resume_workshop_service.master_document(user_id_from_request(request))


@app.put("/api/v1/resume/master")
async def api_resume_master_save(request: Request, payload: dict):
    try:
        return resume_workshop_service.save_master(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/resume/variants")
async def api_resume_variant(request: Request, payload: dict):
    """从主简历派生岗位变体,并返回与主简历的行级差异。"""
    try:
        return resume_workshop_service.make_variant(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.patch("/api/v1/resume/drafts/{draft_id}")
async def api_draft_update(request: Request, draft_id: str, payload: dict):
    """草稿可编辑(此前只能重新生成)。"""
    try:
        return resume_workshop_service.update_draft(user_id_from_request(request), draft_id, payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/resume/tailor-draft")
async def api_tailor_draft(request: Request, payload: dict):
    try:
        return resume_workshop_service.tailor_draft(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/resume/claims/validate")
async def api_claims_validate(request: Request, payload: dict):
    try:
        return resume_workshop_service.validate_claims(user_id_from_request(request), payload["draft_id"])
    except (ValueError, KeyError) as e:
        raise _http(e)


@app.post("/api/v1/resume/versions/{draft_id}/review")
async def api_draft_review(request: Request, draft_id: str, payload: dict):
    try:
        return resume_workshop_service.review_draft(user_id_from_request(request), draft_id, payload)
    except ValueError as e:
        raise _http(e)


@app.get("/api/v1/resume/drafts")
def api_draft_list(request: Request):
    uid = user_id_from_request(request)
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT * FROM resume_draft_versions WHERE user_id=? ORDER BY created_at DESC LIMIT 30", (uid,)
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        claims = [dict(c) for c in conn.execute(
            "SELECT id, claim_text, fact_ids_json, source_status, review_status FROM resume_draft_claims"
            " WHERE draft_version_id=?", (d["id"],)).fetchall()]
        for c in claims:
            c["fact_ids"] = json.loads(c.pop("fact_ids_json") or "[]")
        d["claims"] = claims
        out.append(d)
    return out


# ---- 自动分析(后台自动跑;这里只读结果与手动重跑) ----
@app.get("/api/v1/analysis/latest")
def api_analysis_latest(request: Request):
    """最近一次自动分析的结果(工作台/竞争力页直接读它)。"""
    from .services import analysis_service

    uid = user_id_from_request(request)
    run = analysis_service.latest_run(uid)
    return {"run": run, "ai": _ai_status()}


@app.get("/api/v1/analysis/runs")
def api_analysis_runs(request: Request, limit: int = Query(10, ge=1, le=30)):
    from .services import analysis_service

    return analysis_service.list_runs(user_id_from_request(request), limit)


@app.post("/api/v1/analysis/run")
async def api_analysis_run(request: Request, payload: dict = None):
    """手动重跑(正常情况下不需要点:采集/导入后会自动跑)。"""
    from .services import analysis_service

    uid = user_id_from_request(request)
    force = bool((payload or {}).get("force"))
    try:
        tid = analysis_service.enqueue(uid, "manual", None, force=force)
    except Exception as e:
        raise _http(e)
    return {"queued": True, "task_id": tid,
            "note": "分析在后台进行;采集或导入岗位后会自动触发,通常不用手动点。"}


def _ai_status() -> dict:
    """如实告诉界面:AI 到底有没有配上。规则结果不会被标成 AI。"""
    try:
        from .services import ai_config_service

        cfg = ai_config_service.get_config()
        ready = bool(cfg.get("enabled") and cfg.get("base_url") and cfg.get("model"))
        return {"configured": ready, "model": cfg.get("model") or None}
    except Exception:
        return {"configured": False, "model": None}


# ---- AI 模型配置(界面可配;Key 本地混淆存储,永不回显/入日志) ----
@app.get("/api/v1/ai/config")
def api_ai_config(request: Request):
    return ai_config_service.get_config()


@app.post("/api/v1/ai/config")
async def api_ai_config_save(request: Request, payload: dict):
    try:
        return ai_config_service.save_config(user_id_from_request(request), payload)
    except ValueError as e:
        raise _http(e)


@app.post("/api/v1/ai/test")
async def api_ai_test(request: Request):
    try:
        return await ai_config_service.test_connection(user_id_from_request(request))
    except ValueError as e:
        raise _http(e)
