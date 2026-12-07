"""中国公共招聘网真实数据连接器(公开列表 JSON,手动触发同步)。

合规边界(与交付包 docs03 一致):
- 仅读取公开列表页返回的结构化字段,不绕过任何技术措施,无 Cookie/登录;
- 记录来源、授权依据(公开公共服务信息)、原始链接与同步时间;
- 频率限制:每次同步最多 N 页、页间休眠,手动触发为主。
"""
from __future__ import annotations

import json
import re
import time

import httpx

from .. import config
from ..db import database
from ..security import audit, sanitizer

BASE = "http://job.mohrss.gov.cn"
LIST_URL = BASE + "/cjobs/jobinfolist/listJobinfolist"
SOURCE_CODE = "mohrss_public"
SOURCE_TYPE = "public_service"
AUTH_BASIS = "人社部公共就业服务公开信息(公开网页,无登录,频率受限手动同步)"
SOURCE_TYPE_MAP = {"public_service": "public_service"}

FIELD_ALIASES = {
    "aca111_": "职业分类",
    "acb22a": "招聘条件",
    "acb241": "薪资下限",
    "acb242": "薪资上限",
}


def _fetch_page(page: int, keyword: str = "", area: str = "", client: httpx.Client | None = None) -> list[dict]:
    """抓取一页并解析 findjoblist JSON。"""
    c = client or httpx.Client(timeout=30, headers={"User-Agent": "Mozilla/5.0 (JobPilot manual sync)"})
    params = {
        "pageNo": page, "ACB241": "", "rowid": "", "AAE397": "", "textfield": keyword,
        "aab019_t": "", "aab019": "", "aab020_t": "", "aab020": "", "aab022_t": "", "aab022": "",
        "acb239_t": "", "acb239": "", "acb228_t": "", "acb228": "", "aac011_t": "", "aac011": "",
        "searchtype": "", "orderType": "score", "zcType": "", "AREA": area, "AREA_name": "",
        "ACA111": "", "ACA111_name": "", "s_aae397": "", "s_acb241": "0",
    }
    resp = c.get(LIST_URL, params=params)
    resp.raise_for_status()
    html = resp.text
    m = re.search(r'name="findjoblist"\s+value="([^"]*)"', html)
    if not m:
        return []
    raw = m.group(1).replace("&#034;", '"')
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return items if isinstance(items, list) else []


def _map_item(raw: dict) -> dict:
    """原始字段 -> JobPilot 岗位标准化模型。"""
    aab001 = str(raw.get("aab001") or raw.get("lkey") or "")
    title = (raw.get("aca112") or raw.get("aca111_") or "未命名岗位").strip()
    company = (raw.get("acb202") or raw.get("aab004") or "").strip()
    area = (raw.get("area_") or raw.get("aab302") or "").strip()
    sal_min = raw.get("acb241")
    sal_max = raw.get("acb242")
    try:
        sal_min = int(sal_min) if sal_min not in (None, "", "0") else None
        sal_max = int(sal_max) if sal_max not in (None, "", "0") else None
    except (TypeError, ValueError):
        sal_min = sal_max = None
    salary = {
        "min": sal_min, "max": sal_max, "currency": "CNY", "period": "month",
        "unit": "pre_tax", "display": f"{sal_min}-{sal_max} 元/月" if sal_min or sal_max else "面议",
    }
    aac011 = str(raw.get("aac011") or "")  # 工作经验代码
    exp_map = {"1": "1年以上", "2": "2年以上", "3": "3年以上", "5": "无经验要求", "0": "不限"}
    published = raw.get("s_ctime") or raw.get("s_aae395") or None
    from datetime import datetime
    published_iso = None
    if published:
        try:
            published_iso = datetime.strptime(published[:10], "%Y-%m-%d").strftime("%Y-%m-%dT00:00:00.000Z")
        except ValueError:
            published_iso = None
    return {
        "source_record_id": aab001,
        "title": title[:120],
        "company_name": company[:120],
        "career_track": "white_collar",  # 公共招聘网以行政/专业技术人员为主;蓝领分类在aca111_细分,先默认并保留分类字段
        "category_code": (raw.get("aca111") or "").strip(),
        "category_name": (raw.get("aca111_") or "").strip(),
        "location": {"city": area, "worksite_text": (raw.get("aae006") or "").strip() or None},
        "salary": salary,
        "description_text": " | ".join(
            filter(None, [
                f"职业分类: {raw.get('aca111_') or '未分类'}",
                f"招聘条件: {raw.get('acb22a') or '见原文'}",
                f"招聘人数: {raw.get('acb221') or '不限'}人" if raw.get("acb221") else "",
                f"联系人: {raw.get('aae004') or ''}",
                f"工作地址: {raw.get('aae006') or ''}",
                f"更新日期: {raw.get('s_uptime') or ''}",
            ])),
        "source_url": (raw.get("ace760") or f"{BASE}/cjobs/jobinfolist/listJobinfolist?pageNo=1").strip(),
        "published_at": published_iso,
        "contact_person": (raw.get("aae004") or "").strip() or None,
        "employer_org": (raw.get("org_") or "").strip() or None,
    }


def sync_mohrss(user_id: str, pages: int = 2, keyword: str = "", area: str = "") -> dict:
    """手动同步公开岗位(默认 2 页,页间 1.5s 休眠)。幂等:按 source_record_id 去重。"""
    from .source_registry import get_source_by_code

    src = get_source_by_code(SOURCE_CODE)
    if not src:
        raise ValueError("mohrss_public 数据源未初始化")
    conn = database.get_conn()
    now = database.utcnow()
    imported, updated, skipped = 0, 0, 0
    seen_prints: set[str] = set()
    with httpx.Client(timeout=30, headers={"User-Agent": "Mozilla/5.0 (JobPilot manual sync)"}) as client:
        for page in range(1, max(1, pages) + 1):
            try:
                items = _fetch_page(page, keyword=keyword, area=area, client=client)
            except Exception as e:
                return {"ok": False, "error": f"第 {page} 页抓取失败: {e}", "imported": imported,
                        "updated": updated, "skipped": skipped}
            if not items:
                break
            with database.tx(immediate=True) as tx:
                for raw in items:
                    job = _map_item(raw)
                    if not job["title"] or not job["company_name"]:
                        skipped += 1
                        continue
                    dkey = job_service_dedupe(job["company_name"], job["title"], job["location"]["city"], "month")
                    if dkey in seen_prints:
                        skipped += 1
                        continue
                    seen_prints.add(dkey)
                    dup = tx.execute(
                        "SELECT id FROM jobs WHERE source_id=? AND source_record_id=? AND status='active'",
                        (src["id"], job["source_record_id"]),
                    ).fetchone()
                    content_hash = sanitizer.content_hash_text(job["description_text"] or job["title"])
                    if dup:
                        tx.execute(
                            "UPDATE jobs SET last_seen_at=?, last_verified_at=?, updated_at=?, salary_json=?,"
                            " description_text=?, location_json=? WHERE id=?",
                            (now, now, now, json.dumps(job["salary"], ensure_ascii=False),
                             job["description_text"], json.dumps(job["location"], ensure_ascii=False), dup["id"]),
                        )
                        updated += 1
                        continue
                    tx.execute(
                        "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
                        " title, company_name, career_track, category_code, location_json, salary_json,"
                        " requirements_json, blue_collar_terms_json, description_text, published_at,"
                        " first_seen_at, last_seen_at, last_verified_at, source_confidence, content_hash,"
                        " dedupe_key, is_demo, status, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            sanitizer.new_id(), user_id, src["id"], job["source_record_id"], job["source_url"],
                            "official_api", job["title"], job["company_name"], job["career_track"],
                            job["category_code"], json.dumps(job["location"], ensure_ascii=False),
                            json.dumps(job["salary"], ensure_ascii=False), "{}", None,
                            job["description_text"], job["published_at"], now, now, now, 0.95,
                            content_hash, dkey, 0, "active", now, now,
                        ),
                    )
                    imported += 1
            time.sleep(1.5)  # 频率限制:页间休眠
    audit.log_action(user_id, "source.sync.mohrss", "source", src["id"],
                     detail=f"pages={pages} imported={imported} updated={updated}", actor="user")
    return {"ok": True, "imported": imported, "updated": updated, "skipped": skipped,
            "authorization_basis": AUTH_BASIS, "note": "公开数据手动同步完成;仅限个人求职辅助使用"}


def job_service_dedupe(company: str, title: str, city: str | None, period: str) -> str:
    """与 job_service 同规则的去重键。"""
    import hashlib
    norm_company = re.sub(r"(有限公司|股份|集团|（.*?）|\(.*?\))", "", company or "").strip().lower()
    raw = f"{norm_company}|{title.strip().lower()}|{city or ''}|{period}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
