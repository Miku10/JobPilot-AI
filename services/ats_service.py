"""公司自有招聘系统(Greenhouse / Lever / Ashby)公开岗位采集。

合规边界(与 mohrss_service 一致):
- 只读公开招聘板的公开 JSON 接口,不使用 Cookie/登录,不绕过任何技术措施;
- Greenhouse / Lever / Ashby 的 job board API 本身就是给外部消费的公开接口;
- 记录来源、原始链接、同步时间;频率受限、手动触发为主,仅限个人求职辅助。

为什么值得接:招聘站数据只有单一来源,且岗位描述常被裁剪;
公司自有板上的 JD 是原始版本(含团队、地点、薪资区间),更适合做匹配与关键词覆盖。
"""
from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime, timezone

import httpx

from ..db import database
from ..security import audit, sanitizer
from .mohrss_service import job_service_dedupe

AUTH_BASIS = "公司公开招聘板(ATS)公开 JSON 接口,无登录、无 Cookie,手动触发、频率受限"
UA = {"User-Agent": "JobPilot manual sync (personal job search)"}

PROVIDERS = {
    "greenhouse": {
        "name": "Greenhouse",
        "url": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true",
        "source_code": "greenhouse",
    },
    "lever": {
        "name": "Lever",
        "url": "https://api.lever.co/v0/postings/{token}?mode=json",
        "source_code": "lever",
    },
    "ashby": {
        "name": "Ashby",
        "url": "https://api.ashbyhq.com/posting-api/job-board/{token}",
        "source_code": "ashby",
    },
}

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"[ \t\u00a0]+")


def _strip_html(value: str) -> str:
    text = str(value or "")
    # Greenhouse 的 content 是转义过的 HTML,先还原一次再剥标签
    text = html.unescape(text)
    text = _TAG_RE.sub("\n", text)
    text = html.unescape(text)
    lines = [_SPACE_RE.sub(" ", ln).strip() for ln in text.split("\n")]
    return "\n".join([ln for ln in lines if ln])[:6000]


def _city_of(location: str) -> str:
    raw = str(location or "").strip()
    if not raw:
        return ""
    head = re.split(r"[,;/|·]", raw)[0].strip()
    return head[:20]


def _company_of(token: str, raw: dict) -> str:
    named = raw.get("organizationName") or raw.get("company") or raw.get("companyName")
    if named:
        return str(named)[:60]
    return str(token).replace("-", " ").replace("_", " ").title()[:60]


def _map_greenhouse(raw: dict, token: str) -> dict:
    loc = (raw.get("location") or {}).get("name") or ""
    return {
        "source_record_id": str(raw.get("id") or ""),
        "title": str(raw.get("title") or "").strip(),
        "company_name": _company_of(token, raw),
        "career_track": "white_collar",
        "category_code": None,
        "location": {"city": _city_of(loc), "raw": loc[:60]},
        "salary": {},
        "description_text": _strip_html(raw.get("content") or ""),
        "published_at": str(raw.get("updated_at") or "")[:32] or None,
        "source_url": str(raw.get("absolute_url") or "") or None,
    }


def _lever_body(raw: dict) -> str:
    """Lever 的正文分三处:description(Plain)、opening、lists。
    只取 descriptionPlain 会让一部分岗位描述为空(实测 Dentist 等就是这种)。"""
    parts: list[str] = []
    for key in ("openingPlain", "descriptionPlain", "additionalPlain"):
        val = raw.get(key)
        if val:
            parts.append(str(val))
    if not parts:
        for key in ("opening", "description", "additional"):
            val = raw.get(key)
            if val:
                parts.append(_strip_html(str(val)))
    for group in (raw.get("lists") or []):
        if not isinstance(group, dict):
            continue
        head = str(group.get("text") or "").strip()
        if head:
            parts.append(head)
        body = group.get("content") or ""
        if body:
            parts.append(_strip_html(str(body)))
    return "\n".join(p for p in parts if p and p.strip())


def _map_lever(raw: dict, token: str) -> dict:
    cats = raw.get("categories") or {}
    loc = cats.get("location") or ""
    created = raw.get("createdAt")
    published = None
    if isinstance(created, (int, float)):
        published = datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat()
    desc = _lever_body(raw)
    return {
        "source_record_id": str(raw.get("id") or ""),
        "title": str(raw.get("text") or "").strip(),
        "company_name": _company_of(token, raw),
        "career_track": "white_collar",
        "category_code": None,
        "location": {"city": _city_of(loc), "raw": str(loc)[:60]},
        "salary": {},
        "description_text": _strip_html(desc)[:6000],
        "published_at": published,
        "source_url": str(raw.get("hostedUrl") or "") or None,
    }


def _map_ashby(raw: dict, token: str) -> dict:
    loc = raw.get("location") or raw.get("secondaryLocations") or ""
    if isinstance(loc, list):
        loc = ", ".join([str((x or {}).get("location") if isinstance(x, dict) else x) for x in loc][:3])
    desc = raw.get("descriptionPlain") or _strip_html(raw.get("descriptionHtml") or "")
    return {
        "source_record_id": str(raw.get("id") or ""),
        "title": str(raw.get("title") or "").strip(),
        "company_name": _company_of(token, raw),
        "career_track": "white_collar",
        "category_code": None,
        "location": {"city": _city_of(loc), "raw": str(loc)[:60]},
        "salary": {},
        "description_text": _strip_html(desc)[:6000],
        "published_at": str(raw.get("publishedAt") or "")[:32] or None,
        "source_url": str(raw.get("jobUrl") or "") or None,
    }


MAPPERS = {"greenhouse": _map_greenhouse, "lever": _map_lever, "ashby": _map_ashby}


def supported_providers() -> list[dict]:
    return [{"provider": k, "name": v["name"]} for k, v in PROVIDERS.items()]


def fetch_board(provider: str, token: str, limit: int = 50,
                client: httpx.Client | None = None) -> list[dict]:
    """拉一个招聘板,返回归一化后的岗位列表。"""
    if provider not in PROVIDERS:
        raise ValueError(f"不支持的来源:{provider}")
    token = re.sub(r"[^A-Za-z0-9_.-]", "", str(token or ""))
    if not token:
        raise ValueError("company token 不能为空")
    url = PROVIDERS[provider]["url"].format(token=token)
    c = client or httpx.Client(timeout=30, headers=UA)
    resp = c.get(url)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        rows = data.get("jobs") or data.get("postings") or []
    elif isinstance(data, list):
        rows = data
    else:
        rows = []
    mapper = MAPPERS[provider]
    return [mapper(r, token) for r in rows[:max(1, limit)] if isinstance(r, dict)]


def sync_ats(user_id: str, provider: str, tokens: list[str], limit: int = 50) -> dict:
    """手动同步若干公司的公开招聘板;按 (source_id, source_record_id) 幂等。"""
    from .source_registry import get_source_by_code

    code = PROVIDERS.get(provider, {}).get("source_code")
    src = get_source_by_code(code) if code else None
    if not src:
        raise ValueError(f"{provider} 数据源未初始化(需要重启服务以写入注册表)")

    conn = database.get_conn()
    now = database.utcnow()
    imported = updated = skipped = 0
    errors: list[str] = []
    per_board: list[dict] = []

    with httpx.Client(timeout=30, headers=UA) as client:
        for token in tokens:
            try:
                jobs = fetch_board(provider, token, limit=limit, client=client)
            except Exception as e:                      # 单个板失败不影响其他板
                errors.append(f"{token}: {type(e).__name__}: {e}"[:160])
                per_board.append({"token": token, "ok": False, "fetched": 0})
                continue
            got = 0
            with database.tx(immediate=True) as tx:
                for job in jobs:
                    if not job["title"] or not job["company_name"] or not job["source_record_id"]:
                        skipped += 1
                        continue
                    # 正文太短的不要:抓进来也没法做匹配和关键词覆盖,只会污染岗位库
                    if len(job["description_text"] or "") < 40:
                        skipped += 1
                        continue
                    dkey = job_service_dedupe(job["company_name"], job["title"],
                                              job["location"].get("city"), "month")
                    dup = tx.execute(
                        "SELECT id FROM jobs WHERE source_id=? AND source_record_id=? AND status='active'",
                        (src["id"], job["source_record_id"]),
                    ).fetchone()
                    content_hash = sanitizer.content_hash_text(job["description_text"] or job["title"])
                    if dup:
                        tx.execute(
                            "UPDATE jobs SET last_seen_at=?, last_verified_at=?, updated_at=?,"
                            " description_text=?, location_json=? WHERE id=?",
                            (now, now, now, job["description_text"],
                             json.dumps(job["location"], ensure_ascii=False), dup["id"]),
                        )
                        updated += 1
                        got += 1
                        continue
                    tx.execute(
                        "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
                        " title, company_name, career_track, category_code, location_json, salary_json,"
                        " requirements_json, blue_collar_terms_json, description_text, published_at,"
                        " first_seen_at, last_seen_at, last_verified_at, source_confidence, content_hash,"
                        " dedupe_key, is_demo, status, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            sanitizer.new_id(), user_id, src["id"], job["source_record_id"],
                            job["source_url"], "official_api", job["title"], job["company_name"],
                            job["career_track"], job["category_code"],
                            json.dumps(job["location"], ensure_ascii=False),
                            json.dumps(job["salary"], ensure_ascii=False), "{}", None,
                            job["description_text"], job["published_at"], now, now, now, 0.9,
                            content_hash, dkey, 0, "active", now, now,
                        ),
                    )
                    imported += 1
                    got += 1
            per_board.append({"token": token, "ok": True, "fetched": len(jobs), "written": got})
            time.sleep(0.8)     # 频率限制:板间休眠

    audit.log_action(user_id, f"source.sync.{provider}", "source", src["id"],
                     detail=f"boards={len(tokens)} imported={imported} updated={updated}", actor="user")
    return {"ok": True, "provider": provider, "imported": imported, "updated": updated,
            "skipped": skipped, "boards": per_board, "errors": errors,
            "authorization_basis": AUTH_BASIS,
            "note": "公司公开招聘板同步完成;仅限个人求职辅助使用"}
