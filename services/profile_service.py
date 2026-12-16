"""画像服务:职业画像 CRUD(PRD 5.1)。"""
from __future__ import annotations

import json
import re

from ..db import database
from ..security import audit, sanitizer

PROFILE_TYPES = ("white_collar", "blue_collar", "hybrid")


def create_profile(user_id: str, payload: dict) -> dict:
    ptype = payload.get("profile_type")
    if ptype not in PROFILE_TYPES:
        raise ValueError("profile_type 必须是 white_collar/blue_collar/hybrid")
    title = (payload.get("title") or "").strip()
    if not title:
        raise ValueError("画像名称必填")
    pid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx() as tx:
        tx.execute(
            "INSERT INTO career_profiles (id, user_id, profile_type, title, summary, skills, experience, education,"
            " certificates, preferences, constraints_json, source_resume_ids, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid, user_id, ptype, title, payload.get("summary") or "",
                json.dumps(payload.get("skills") or [], ensure_ascii=False),
                json.dumps(payload.get("experience") or [], ensure_ascii=False),
                json.dumps(payload.get("education") or [], ensure_ascii=False),
                json.dumps(payload.get("certificates") or [], ensure_ascii=False),
                json.dumps(payload.get("preferences") or {}, ensure_ascii=False),
                json.dumps(payload.get("constraints") or {}, ensure_ascii=False),
                json.dumps(payload.get("source_resume_ids") or [], ensure_ascii=False),
                now, now,
            ),
        )
    return get_profile(pid, user_id)


def update_profile(profile_id: str, user_id: str, payload: dict) -> dict:
    existing = get_profile(profile_id, user_id)
    if not existing:
        raise ValueError("画像不存在")
    fields = {}
    if payload.get("title"):
        fields["title"] = payload["title"].strip()
    if "summary" in payload:
        fields["summary"] = payload["summary"] or ""
    for k in ("skills", "experience", "education", "certificates", "preferences", "constraints", "source_resume_ids"):
        if k in payload:
            fields[k] = json.dumps(payload[k], ensure_ascii=False)
    if payload.get("profile_type") in PROFILE_TYPES:
        fields["profile_type"] = payload["profile_type"]
    if not fields:
        return existing
    sets = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [database.utcnow(), profile_id]
    with database.tx() as tx:
        # 目标隔离:只更新本人的画像(验收:修改一个目标不得覆盖其他目标)
        tx.execute(f"UPDATE career_profiles SET {sets}, updated_at=? WHERE id=? AND user_id=?", vals + [user_id])
    return get_profile(profile_id, user_id)


def _clean_skills(items) -> list[str]:
    """技能列表归一:拆开历史脏数据里连成一串的值,并去重。"""
    from . import resume_service

    return resume_service.normalize_skills(items or [])


def _clean_experience(items) -> list:
    """经历列表归一。

    历史脏数据里出现过两种坏形态,都会让界面上每个字单独成一行:
    - 字符串被逐字符拆开;
    - 每个字被包成一个条目 dict(``{"org": "智", "text": "智"}``)。
    这里把连续的单字符条目合并回一段,正常条目保持原样。
    """
    def char_of(item):
        if isinstance(item, str) and len(item) <= 1:
            return item
        if isinstance(item, dict):
            vals = [str(item.get(k) or "") for k in ("org", "role", "text", "period")]
            vals = [v for v in vals if v]
            if vals and all(len(v) <= 1 for v in vals) and len(set(vals)) == 1:
                return vals[0]
        return None

    out = []
    buf = []
    for item in items or []:
        ch = char_of(item)
        if ch is not None:
            buf.append(ch)
            continue
        if buf:
            out.append("".join(buf))
            buf = []
        out.append(item)
    if buf:
        out.append("".join(buf))
    return out


def sync_preferences_from_resume(user_id: str) -> dict:
    """简历更新后同步画像的城市/薪资/标题。

    用户反馈:简历里写了 4 个期望城市,匹配却说"不在期望城市 ['长沙市'] 内"。
    根因是画像里的 preferences 是旧值 —— 简历重解析后没人更新画像。
    """
    from . import resume_service

    latest = resume_service.latest_parsed(user_id)
    if not latest:
        return {"updated": False, "reason": "还没有解析过的简历"}
    vals = resume_service.field_values(latest)
    city_raw = str(vals.get("expected_city") or "")
    cities = [c for c in re.split(r"[,，/、;；\s]+", city_raw) if c]
    salary = None
    try:
        salary = job_service.parse_salary_text(str(vals.get("expected_salary") or ""))
    except Exception:
        salary = None

    conn = database.get_conn()
    row = conn.execute(
        "SELECT id, preferences, constraints_json, title FROM career_profiles"
        " WHERE user_id=? ORDER BY updated_at DESC LIMIT 1", (user_id,)).fetchone()
    if not row:
        return {"updated": False, "reason": "还没有求职画像"}
    prefs = {}
    try:
        prefs = json.loads(row["preferences"] or "{}")
    except json.JSONDecodeError:
        prefs = {}
    before = list(prefs.get("cities") or [])
    if cities:
        prefs["cities"] = cities
    if salary and salary.get("min"):
        prefs["salary_min"] = salary["min"]
        prefs["salary_period"] = salary.get("period") or "month"

    # 标题里不要再带城市前缀(城市可能有 4 个,取第一个会误导)
    title = row["title"] or ""
    role = str(vals.get("target_role") or "").strip()
    if role and (not title or any(title.startswith(c) for c in before)):
        title = role[:60]

    with database.tx(immediate=True) as tx:
        tx.execute("UPDATE career_profiles SET preferences=?, title=?, updated_at=? WHERE id=?",
                   (json.dumps(prefs, ensure_ascii=False), title, database.utcnow(), row["id"]))
    audit.log_action(user_id, "profile.sync_from_resume", "career_profile", row["id"], actor="system")
    return {"updated": True, "cities_before": before, "cities_after": prefs.get("cities"), "title": title}


def get_profile(profile_id: str, user_id: str) -> dict | None:
    row = database.get_conn().execute(
        "SELECT * FROM career_profiles WHERE id=? AND user_id=?", (profile_id, user_id)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["skills"] = _clean_skills(json.loads(d["skills"] or "[]"))
    d["experience"] = _clean_experience(json.loads(d["experience"] or "[]"))
    for k in ("education", "certificates", "source_resume_ids"):
        d[k] = json.loads(d[k] or "[]")
    d["preferences"] = json.loads(d["preferences"] or "{}")
    d["constraints"] = json.loads(d.pop("constraints_json") or "{}")
    return d


def list_profiles(user_id: str) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT * FROM career_profiles WHERE user_id=? ORDER BY created_at", (user_id,)
    ).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        d["skills"] = _clean_skills(json.loads(d["skills"] or "[]"))
        d["experience"] = _clean_experience(json.loads(d["experience"] or "[]"))
        for k in ("education", "certificates", "source_resume_ids"):
            d[k] = json.loads(d[k] or "[]")
        d["preferences"] = json.loads(d["preferences"] or "{}")
        d["constraints"] = json.loads(d.pop("constraints_json") or "{}")
        out.append(d)
    return out


def delete_profile(profile_id: str, user_id: str) -> dict:
    with database.tx() as tx:
        cur = tx.execute("DELETE FROM career_profiles WHERE id=? AND user_id=?", (profile_id, user_id))
        if cur.rowcount == 0:
            raise ValueError("画像不存在")
    return {"deleted": profile_id}


# 蓝领工种/证书线索(用于自动判定职业类型)
def _exp_entry(e):
    """把解析出的经历条目规整为画像存储结构(兼容旧的纯字符串格式)。"""
    if isinstance(e, dict):
        return {
            "kind": e.get("kind") or "work",
            "period": e.get("period") or "",
            "org": e.get("org") or "",
            "role": e.get("role") or "",
            "text": " ".join(x for x in (e.get("org"), e.get("role"), e.get("period")) if x),
            "details": (e.get("details") or [])[:6],
        }
    return {"kind": "work", "period": "", "org": str(e)[:80], "role": "",
            "text": str(e)[:120], "details": []}


_BLUE_HINTS = ("电工", "焊工", "木工", "瓦工", "叉车", "起重", "维修", "搬运", "司机",
               "普工", "学徒", "保安", "保洁", "安装", "工地", "车间")


def draft_from_resume(user_id: str) -> dict:
    """从最近一次简历解析结果生成画像草稿。

    产品原则:已能自动获得的内容不让用户重填,用户只做确认与修改。
    草稿不落库;低置信度字段带 needs_review 标记,界面据此提示。
    """
    from . import job_service, resume_service

    latest = resume_service.latest_parsed(user_id)
    if not latest:
        return {"available": False, "reason": "还没有已解析的简历;上传简历后画像会自动带出内容。"}

    vals = resume_service.field_values(latest)
    parsed_skills = resume_service.normalize_skills(vals.get("skills") or [])
    certs = resume_service.normalize_skills(vals.get("certificates") or [])
    skills = list(dict.fromkeys(parsed_skills + certs))

    def _exp_text(x):
        """经历条目可能是结构化 dict 或旧格式字符串,统一成一行文本。"""
        if isinstance(x, dict):
            return " ".join(str(x.get(k) or "") for k in ("org", "role", "period"))
        return str(x)

    exp_items = vals.get("experience") or []
    # 蓝领判定只看"工作/项目"条目,不看教育经历
    job_blob = " ".join(_exp_text(x) for x in exp_items
                        if not (isinstance(x, dict) and x.get("kind") == "education"))
    blob = " ".join(skills + [job_blob, str(vals.get("expected_salary") or "")])
    is_blue = latest.get("resume_profile_type") == "blue_collar" or any(h in blob for h in _BLUE_HINTS)
    profile_type = "blue_collar" if is_blue else "white_collar"

    city_raw = str(vals.get("expected_city") or "")
    cities = [c for c in re.split(r"[,，/、;；\s]+", city_raw) if c]
    salary = job_service.parse_salary_text(str(vals.get("expected_salary") or ""))

    # 优先级:简历写明的意向岗位 > 城市+首个技能 > 兜底
    # 有意向岗位时不再拼城市前缀:画像名应当就是那个人想做的岗位,
    # 拼成"长沙市 Agent"既难读也不像个人主页上的标题。
    role_hint = str(vals.get("target_role") or "").strip()
    if role_hint:
        title = role_hint
    else:
        title_bits = [cities[0] if cities else "", skills[0] if skills else "求职目标"]
        title = " ".join(t for t in title_bits if t).strip() or "我的求职目标"
    title = title[:60]

    summary_bits = []
    if vals.get("name"):
        summary_bits.append(str(vals["name"]))
    if vals.get("education"):
        summary_bits.append(str(vals["education"]))
    if salary.get("display"):
        summary_bits.append(f"期望 {salary['display']}")

    provenance = {}
    for key in ("skills", "certificates", "experience", "education", "expected_city", "expected_salary"):
        meta = resume_service.field_meta(latest, key)
        if meta:
            provenance[key] = {
                "confidence": meta.get("confidence"),
                "evidence_ref": meta.get("evidence_ref"),
                "review_status": meta.get("review_status"),
            }

    return {
        "available": True,
        "source": {
            "resume_id": latest["resume_id"],
            "resume_version_id": latest["version_id"],
            "resume_name": latest["resume_name"],
            "parse_status": latest["parse_status"],
            "needs_review_keys": latest.get("needs_review_keys") or [],
        },
        "profile_type": profile_type,
        "title": title,
        "summary": " · ".join(summary_bits),
        "skills": skills,
        "certificates": [{"name": c, "status": "用户上传,未官方验真"} for c in certs],
        "experience": [_exp_entry(e) for e in (vals.get("experience") or [])],
        "education": [{"level": str(vals.get("education"))}] if vals.get("education") else [],
        "preferences": {
            "cities": cities,
            "salary_min": salary.get("min"),
            "salary_period": salary.get("period") if salary.get("period") != "negotiable" else None,
        },
        "constraints": {},
        "source_resume_ids": [latest["resume_id"]],
        "field_provenance": provenance,
        "note": "以下内容来自简历解析,已自动带出;你只需确认或修改,不需要重新输入。",
    }
