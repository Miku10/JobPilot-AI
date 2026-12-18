"""岗位服务:手动导入、标准化、去重、版本、失效、搜索。

PRD 5.4/5.5 + docs04 3.6:
- 来源溯源(source/source_method/source_url/first_seen/last_verified)必填;
- 去重依据规范化企业名+岗位名+地点+薪资周期,唯一索引兜底;
- 变更生成 job_versions;演示数据 is_demo=1。
"""
from __future__ import annotations

from datetime import datetime

import hashlib
import json
import re

from ..db import database
from ..security import sanitizer

SALARY_PERIODS = ("hour", "day", "month", "year", "piece", "project", "negotiable")

_CITY_ALIASES = {
    "北京": "北京市", "上海": "上海市", "广州": "广州市", "深圳": "深圳市",
    "东莞": "东莞市", "杭州": "杭州市", "成都": "成都市", "武汉": "武汉市",
}


def _normalize_city(city: str | None) -> str | None:
    if not city:
        return None
    city = city.strip()
    for k, v in _CITY_ALIASES.items():
        if city.startswith(k):
            return v
    return city


def parse_salary_text(text: str | None) -> dict:
    """解析薪资文本,保留单位与计薪周期(docs05 4.4:400元/天 vs 12K/月 不无条件换算)。"""
    out: dict = {"min": None, "max": None, "currency": "CNY", "period": "negotiable",
                 "unit": "pre_tax", "display": text or ""}
    if not text:
        return out
    t = text.replace(",", "").replace(" ", "")
    period = None
    if re.search(r"/天|/日|元/天|每天|日薪|一天", t):
        period = "day"
    elif re.search(r"/月|月薪|每月|K/月|万/月", t):
        period = "month"
    elif re.search(r"/年|年薪|每年", t):
        period = "year"
    elif re.search(r"/时|/小时|时薪|每小时", t):
        period = "hour"
    elif re.search(r"计件|按件", t):
        period = "piece"
    elif re.search(r"包工|按项目", t):
        period = "project"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[kK千]?\s*[-–~到]\s*(\d+(?:\.\d+)?)\s*[kK千万]?", t)
    single = re.search(r"(\d+(?:\.\d+)?)\s*[kK千]?", t)
    mult = 1
    if re.search(r"\d\s*[kK千]", t):
        mult = 1000
    elif re.search(r"\d\s*万", t):
        mult = 10000
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if mult == 1000 and lo < 100:
            lo, hi = lo * 1000, hi * 1000
        elif mult == 10000 and lo < 100:
            lo, hi = lo * 10000, hi * 10000
        out["min"], out["max"] = int(lo), int(hi)
    elif single:
        v = float(single.group(1))
        if mult == 1000 and v < 100:
            v *= 1000
        elif mult == 10000 and v < 100:
            v *= 10000
        out["min"] = out["max"] = int(v)
    out["period"] = period or out["period"]
    # 中文招聘文本里的 "20-30K" / "1.5-2万" 几乎都是月薪,只是没写"/月"。
    # 此前一律落到 negotiable,连带匹配里"计薪周期不同"直接把薪资维度打到 0.4,
    # 用户看到的解释还是"期望(None)"。这里按行业惯例补默认周期,但仍只在
    # 能识别出金额时补,不猜。
    if period is None and out["min"] is not None:
        if mult in (1000, 10000):
            out["period"] = "month"
        elif out["min"] >= 1000:
            out["period"] = "month"
    if out["min"] is None and out["max"] is None:
        out["period"] = "negotiable"
    return out


def _dedupe_key(company: str, title: str, city: str | None, period: str) -> str:
    norm_company = re.sub(r"(有限公司|股份|集团|（.*?）|\(.*?\))", "", company or "").strip().lower()
    norm_title = title.strip().lower()
    raw = f"{norm_company}|{norm_title}|{city or ''}|{period}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _find_duplicate(conn, dedupe_key: str) -> dict | None:
    if not dedupe_key:
        return None
    row = conn.execute(
        "SELECT * FROM jobs WHERE dedupe_key=? AND status='active' LIMIT 1", (dedupe_key,)
    ).fetchone()
    return dict(row) if row else None


def _snapshot(job_row: dict) -> dict:
    return {
        "title": job_row["title"],
        "company_name": job_row["company_name"],
        "salary": json.loads(job_row["salary_json"]),
        "location": json.loads(job_row["location_json"]),
        "description_text": job_row["description_text"][:2000],
        "status": job_row["status"],
    }


def _diff_summary(old: dict, new: dict) -> list[str]:
    changes = []
    for k in ("title", "company_name", "description_text"):
        if old.get(k) != new.get(k):
            changes.append(k)
    if old.get("salary") != new.get("salary"):
        changes.append("salary")
    if old.get("location") != new.get("location"):
        changes.append("location")
    if old.get("status") != new.get("status"):
        changes.append("status")
    return changes


def import_manual_job(user_id: str, profile_id: str, payload: dict) -> dict:
    """用户主动导入(PRD 5.4;API 示例 5.1)。source_user_attested 必须为真。"""
    if not payload.get("user_attested_source"):
        raise ValueError("必须确认来源为用户本人主动提供(user_attested_source)")
    source_url = payload.get("source_url")
    if source_url:
        source_url = sanitizer.validate_source_url(source_url)
    text = (payload.get("input_text") or "").strip()
    if not text and not payload.get("title"):
        raise ValueError("请提供岗位文本或字段")
    parsed = _parse_job_text(text) if text else {}
    title = (payload.get("title") or parsed.get("title") or "").strip()
    if not title:
        raise ValueError("无法识别岗位名称,请补填")
    company = (payload.get("company_name") or parsed.get("company_name") or "").strip()
    city = _normalize_city(payload.get("city") or parsed.get("city"))
    salary = parse_salary_text(payload.get("salary_text") or parsed.get("salary_text"))
    career_track = payload.get("career_track") or parsed.get("career_track") or "unknown"

    conn = database.get_conn()
    src = conn.execute("SELECT id FROM sources WHERE code='manual'").fetchone()
    if not src:
        raise ValueError("manual 数据源未初始化")
    source_id = src["id"]
    now = database.utcnow()
    dkey = _dedupe_key(company, title, city, salary["period"])
    dup = _find_duplicate(conn, dkey)

    if dup:
        # 已存在:更新 last_seen,必要时建版本(docs04 3.7 变化检测)
        old_snap = _snapshot(dup)
        new_row = dict(dup)
        new_row.update({
            "salary_json": json.dumps(salary, ensure_ascii=False),
            "description_text": text or dup["description_text"],
            "location_json": json.dumps({"city": city}, ensure_ascii=False),
        })
        new_snap = _snapshot(new_row)
        changes = _diff_summary(old_snap, new_snap)
        conn.execute("UPDATE jobs SET last_seen_at=?, updated_at=? WHERE id=?", (now, now, dup["id"]))
        if changes:
            ver_no = conn.execute(
                "SELECT COALESCE(MAX(version_no),0)+1 AS v FROM job_versions WHERE job_id=?", (dup["id"],)
            ).fetchone()["v"]
            conn.execute(
                "INSERT INTO job_versions (id, job_id, version_no, snapshot_json, content_hash, change_summary, captured_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (sanitizer.new_id(), dup["id"], ver_no, json.dumps(new_snap, ensure_ascii=False),
                 sanitizer.content_hash_text(json.dumps(new_snap, ensure_ascii=False)),
                 "变更: " + ", ".join(changes) + "; 来源: 用户导入", now),
            )
            conn.execute(
                "UPDATE jobs SET salary_json=?, description_text=?, location_json=?, updated_at=?, last_verified_at=?"
                " WHERE id=?",
                (new_row["salary_json"], new_row["description_text"], new_row["location_json"], now, now, dup["id"]),
            )
        return {"job_id": dup["id"], "status": "updated" if changes else "seen", "duplicate_of": dup["id"],
                "changes": changes, "source_method": "manual_import", "next_step": "match"}

    job_id = sanitizer.new_id()
    loc = {"city": city, "worksite_text": payload.get("worksite_text")}
    blue = payload.get("blue_collar_terms") or parsed.get("blue_collar_terms")
    # 采集渠道:粘贴文本 / 手动填表(书签采集走 capture_service,渠道为 bookmarklet)
    channel = "paste" if (payload.get("input_text") or "").strip() else "field_form"
    conn.execute(
        "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
        " capture_channel, title, company_name,"
        " career_track, location_json, salary_json, requirements_json, blue_collar_terms_json, description_text,"
        " published_at, first_seen_at, last_seen_at, last_verified_at, source_confidence, content_hash, dedupe_key,"
        " is_demo, status, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            job_id, user_id, source_id, payload.get("source_record_id"), source_url, "manual_import",
            channel,
            title, company, career_track,
            json.dumps(loc, ensure_ascii=False), json.dumps(salary, ensure_ascii=False),
            json.dumps(payload.get("requirements") or {}, ensure_ascii=False),
            json.dumps(blue, ensure_ascii=False) if blue else None,
            text or "", payload.get("published_at"), now, now, now,
            1.0, sanitizer.content_hash_text(text or title), dkey, 0, "active", now, now,
        ),
    )
    return {"job_id": job_id, "status": "normalizing", "source_method": "manual_import",
            "capture_channel": channel, "next_step": "match"}


def _parse_job_text(text: str) -> dict:
    """从粘贴文本启发式提取岗位字段(PRD 7.2)。"""
    out: dict = {}
    m = re.search(r"岗位[:：]\s*([^\n;；]+)", text)
    if m:
        out["title"] = m.group(1).strip()
    m = re.search(r"公司[:：]\s*([^\n;；]+)|企业[:：]\s*([^\n;；]+)", text)
    if m:
        out["company_name"] = (m.group(1) or m.group(2)).strip()
    m = re.search(r"地点[:：]\s*([\u4e00-\u9fa5]{2,10})|城市[:：]\s*([\u4e00-\u9fa5]{2,10})", text)
    if m:
        out["city"] = (m.group(1) or m.group(2)).strip()
    m = re.search(r"薪资[:：]\s*([^\n;；]+)|待遇[:：]\s*([^\n;；]+)", text)
    if m:
        out["salary_text"] = (m.group(1) or m.group(2)).strip()
    if re.search(r"电工|焊工|瓦工|木工|搬运|装卸|普工|学徒|保安|保洁|司机|叉车", text):
        out["career_track"] = "blue_collar"
        terms = {}
        m = re.search(r"工期[:：]\s*([^\n;；]+)", text)
        if m:
            terms["duration"] = m.group(1).strip()
        m = re.search(r"(包吃包住|包吃|包住|提供食宿|食宿自理)", text)
        if m:
            terms["accommodation"] = m.group(1)
        m = re.search(r"结算[:：]\s*([^\n;；]+)|结账[:：]\s*([^\n;；]+)", text)
        if m:
            terms["settlement"] = m.group(1).strip()
        if terms:
            out["blue_collar_terms"] = terms
    elif re.search(r"产品经理|工程师|设计师|运营|开发|销售|经理|专员|助理|实习", text):
        out["career_track"] = "white_collar"
    return out


def _is_stale(last_seen_at: str | None, days: int = 30) -> bool:
    if not last_seen_at:
        return False
    try:
        seen = datetime.fromisoformat(str(last_seen_at).replace("Z", "+00:00"))
        now = datetime.fromisoformat(database.utcnow().replace("Z", "+00:00"))
        return (now - seen).days > days
    except (ValueError, TypeError):
        return False


def job_keyword_coverage(user_id: str, job_id: str) -> dict:
    """JD 关键词覆盖:岗位描述里提到的技能,简历里有没有。

    外部验证过的真实痛点:投递被 ATS 关键词卡住,但求职者不知道差哪几个词。
    这里只用技能词典做匹配,不做语义推测,结果可解释。
    """
    from . import resume_service

    conn = database.get_conn()
    row = conn.execute("SELECT title, description_text FROM jobs WHERE id=? AND user_id=?",
                       (job_id, user_id)).fetchone()
    if not row:
        raise ValueError("岗位不存在")
    desc = str(row["description_text"] or "").lower()
    if not desc:
        return {"total": 0, "covered": [], "missing": [], "coverage_pct": 0,
                "note": "该岗位还没有正文,无法比对关键词"}

    jd_skills: list[str] = []
    for s in conn.execute("SELECT canonical_name, aliases_json FROM skill_taxonomy").fetchall():
        names = [s["canonical_name"]] + (json.loads(s["aliases_json"] or "[]") or [])
        if any(n and str(n).lower() in desc for n in names):
            jd_skills.append(s["canonical_name"])
    if not jd_skills:
        return {"total": 0, "covered": [], "missing": [], "coverage_pct": 0,
                "note": "岗位描述里没有识别到技能关键词"}

    mine: set[str] = set()
    try:
        from . import career_service
        mine = {str(x.get("canonical_name") or "").lower() for x in career_service.list_skills(user_id)}
    except Exception:
        mine = set()
    latest = resume_service.latest_parsed(user_id)
    blob = ""
    if latest:
        vals = resume_service.field_values(latest)
        blob = " ".join([str(vals.get("skills") or ""), str(vals.get("experience") or "")]).lower()

    covered, missing = [], []
    for name in jd_skills:
        low = name.lower()
        if low in mine or low in blob:
            covered.append(name)
        else:
            missing.append(name)
    total = len(jd_skills)
    return {"total": total, "covered": covered, "missing": missing,
            "coverage_pct": round(len(covered) / total * 100) if total else 0,
            "note": "关键词来自岗位正文与技能词典的精确匹配;不做语义推测"}


def search_jobs(user_id: str, query: dict) -> list[dict]:
    """统一搜索(PRD 5.4)。支持关键词/城市/职业类型/薪资周期/来源/状态。"""
    conn = database.get_conn()
    where = ["status='active'"]
    # 30 天没再出现的岗位默认不显示(招聘站上多数已关闭);显式要求时才带出
    if not query.get("include_stale"):
        where.append("(last_seen_at IS NULL OR julianday('now') - julianday(last_seen_at) <= 30)")
    params: list = []
    if query.get("career_track") in ("white_collar", "blue_collar"):
        where.append("career_track=?")
        params.append(query["career_track"])
    if query.get("city"):
        # 用生成列 city 而非在 location_json 上整段 LIKE(后者无法用索引且扫描全部 JSON 文本)
        norm = _normalize_city(query["city"])
        where.append("(city = ? OR city LIKE ?)")
        params.extend([norm, f"{norm}%"])
    if query.get("keyword"):
        where.append("(title LIKE ? OR description_text LIKE ? OR company_name LIKE ?)")
        kw = f"%{query['keyword']}%"
        params.extend([kw, kw, kw])
    if query.get("source_id"):
        where.append("source_id=?")
        params.append(query["source_id"])
    if query.get("salary_period"):
        where.append("salary_json LIKE ?")
        params.append(f'%"{query["salary_period"]}"%')
    limit = min(int(query.get("limit", 50)), 100)
    sql = f"SELECT * FROM jobs WHERE {' AND '.join(where)} ORDER BY first_seen_at DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    saved = {r["job_id"] for r in conn.execute("SELECT job_id FROM saved_jobs WHERE user_id=?", (user_id,)).fetchall()}
    out = []
    for r in rows:
        d = dict(r)
        d["stale"] = _is_stale(d.get("last_seen_at"))
        d["location"] = json.loads(d.pop("location_json") or "{}")
        d["salary"] = json.loads(d.pop("salary_json") or "{}")
        d.pop("requirements_json", None)
        bct = d.pop("blue_collar_terms_json", None)
        d["blue_collar_terms"] = json.loads(bct) if bct else None
        d["saved"] = d["id"] in saved
        out.append(d)
    return out


def get_job(job_id: str, user_id: str) -> dict | None:
    conn = database.get_conn()
    r = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["location"] = json.loads(d.pop("location_json") or "{}")
    d["salary"] = json.loads(d.pop("salary_json") or "{}")
    d["requirements"] = json.loads(d.pop("requirements_json") or "{}")
    bct = d.pop("blue_collar_terms_json", None)
    d["blue_collar_terms"] = json.loads(bct) if bct else None
    versions = [
        dict(v) for v in conn.execute(
            "SELECT id, version_no, change_summary, captured_at FROM job_versions WHERE job_id=? ORDER BY version_no DESC",
            (job_id,),
        ).fetchall()
    ]
    d["versions"] = versions
    saved = conn.execute("SELECT 1 FROM saved_jobs WHERE user_id=? AND job_id=?", (user_id, job_id)).fetchone()
    d["saved"] = bool(saved)
    return d


def mark_job_status(job_id: str, status: str) -> dict:
    """失效/恢复岗位(PRD 5.5;验收 4.3:失效岗位不能继续作为新岗位通知)。"""
    if status not in ("active", "expired", "removed"):
        raise ValueError("非法状态")
    now = database.utcnow()
    with database.tx() as tx:
        cur = tx.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not cur:
            raise ValueError("岗位不存在")
        tx.execute("UPDATE jobs SET status=?, updated_at=?, last_verified_at=? WHERE id=?",
                   (status, now, now, job_id))
    return {"job_id": job_id, "status": status}


def save_job(user_id: str, job_id: str, saved: bool) -> dict:
    if saved:
        database.get_conn().execute(
            "INSERT OR IGNORE INTO saved_jobs (user_id, job_id, saved_at) VALUES (?,?,?)",
            (user_id, job_id, database.utcnow()),
        )
    else:
        database.get_conn().execute("DELETE FROM saved_jobs WHERE user_id=? AND job_id=?", (user_id, job_id))
    return {"job_id": job_id, "saved": saved}
