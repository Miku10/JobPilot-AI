"""从简历解析结果批量导入(技能 / 职业事实)。

产品原则:简历里已有的信息不让用户重打,系统自动带出,用户只做确认与修改。
所有导入项都带来源引用(resume:{version}:{field}:{idx}),可追溯、幂等。
"""
from __future__ import annotations

import json

from ..db import database
from ..security import audit, sanitizer
from . import resume_service


# ------------------------------------------------------------------ 技能
def import_skills_from_resume(user_id: str, resume_version_id: str | None = None) -> dict:
    """把解析出的技能与证书批量写入个人技能档案(状态=用户自述)。"""
    from .career_service import _find_skill, upsert_skill  # 延迟导入避免环

    latest = _resolve_latest(user_id, resume_version_id)
    vals = resume_service.field_values(latest)
    names = list(dict.fromkeys(
        [s for s in (vals.get("skills") or []) if isinstance(s, str)]
        + [c for c in (vals.get("certificates") or []) if isinstance(c, str)]
    ))
    if not names:
        return {"created": [], "skipped": [], "unmatched": [],
                "source": _source_of(latest),
                "note": "简历中未识别到技能或证书,可手动补充。"}

    created, skipped, unmatched = [], [], []
    for name in names:
        skill = _find_skill(name)
        if not skill:
            unmatched.append(name)
            continue
        conn = database.get_conn()
        if conn.execute("SELECT 1 FROM candidate_skills WHERE user_id=? AND skill_id=?",
                        (user_id, skill["id"])).fetchone():
            skipped.append(skill["canonical_name"])
            continue
        upsert_skill(user_id, {
            "skill": skill["canonical_name"],
            "self_level": 3,
            "status": "user_claimed",
            "notes": f"来自简历解析:{latest['resume_name']}",
        })
        created.append(skill["canonical_name"])

    audit.log_action(user_id, "career.skills.import_from_resume", "resume_version",
                     latest["version_id"],
                     detail=f"created={len(created)} skipped={len(skipped)} unmatched={len(unmatched)}",
                     actor="user")
    note = "技能已从简历自动导入(状态为用户自述);补充材料并经你确认后才算已验证。"
    if unmatched:
        # 分隔符与条数上限都要有:此前实测提示会连成一串
        # "词典未收录:AgentDockerFastAPIGitKubernetes…",完全没法读。
        shown = "、".join(unmatched[:6])
        more = f" 等 {len(unmatched)} 项" if len(unmatched) > 6 else ""
        note += f" 词典未收录:{shown}{more}(可在「我的竞争力」手动添加)"
    return {"created": created, "skipped": skipped, "unmatched": unmatched,
            "source": _source_of(latest), "note": note}


# ------------------------------------------------------------------ 事实
_FACT_FIELDS = (
    ("experience", "work"),          # 实际类型按条目 kind 细分
    ("certificates", "certificate"),
    ("education", "user_note"),
)

# 经历条目 kind → 事实类型(教育不能混进工作经历)
_KIND_TO_FACT = {
    "project": "project",
    "work": "work",
    "internship": "work",
    "campus": "responsibility",
    "education": "user_note",
}


def _fact_content(item) -> tuple[str, str]:
    """返回 (fact_type, content)。结构化条目带组织/角色/时间与描述摘要。"""
    if isinstance(item, dict):
        ftype = _KIND_TO_FACT.get(item.get("kind") or "work", "work")
        head = " · ".join(x for x in (item.get("period"), item.get("org"), item.get("role")) if x)
        details = [d for d in (item.get("details") or []) if d]
        body = ";".join(details[:3])
        content = f"{head}｜{body}" if head and body else (head or body)
        return ftype, content[:500]
    return "work", str(item)[:500]


def import_facts_from_resume(user_id: str, resume_version_id: str | None = None) -> dict:
    """把解析出的经历/证书/教育批量写入职业事实库。

    状态一律 pending_verification:解析得到但未由你确认,默认不能进入简历草稿。
    """
    latest = _resolve_latest(user_id, resume_version_id)
    vals = resume_service.field_values(latest)
    conn = database.get_conn()
    now = database.utcnow()
    created, skipped = [], []

    with database.tx(immediate=True) as tx:
        for field, default_type in _FACT_FIELDS:
            items = vals.get(field) or []
            if isinstance(items, str):
                items = [items]
            for idx, item in enumerate(items):
                fact_type, content = _fact_content(item) if field == "experience" \
                    else (default_type, str(item).strip())
                if not content:
                    continue
                ref = f"resume:{latest['version_id']}:{field}:{idx}"
                if tx.execute("SELECT 1 FROM resume_facts WHERE user_id=? AND source_ref=?",
                              (user_id, ref)).fetchone():
                    skipped.append(content[:40])
                    continue
                fid = sanitizer.new_id()
                tx.execute(
                    "INSERT INTO resume_facts (id, user_id, fact_type, content, source_type, source_ref,"
                    " evidence_status, user_confirmed_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (fid, user_id, fact_type, content[:500], "resume_parsed", ref,
                     "pending_verification", None, now, now),
                )
                created.append({"fact_id": fid, "fact_type": fact_type, "content": content[:120]})

    audit.log_action(user_id, "resume.facts.import_from_resume", "resume_version",
                     latest["version_id"],
                     detail=f"created={len(created)} skipped={len(skipped)}", actor="user")
    return {"created": created, "skipped": skipped, "source": _source_of(latest),
            "note": ("事实已从简历自动导入,状态为待核验;逐条确认后才能进入简历草稿。"
                     "确认不等于第三方核验。") if created else "没有可导入的新事实。"}


# ------------------------------------------------------------------ 建议词
def resume_suggestions(user_id: str) -> dict:
    """给界面用的自动填充建议(技能候选、画像草稿线索)。"""
    latest = _resolve_latest(user_id, None, required=False)
    if not latest:
        return {"available": False}
    vals = resume_service.field_values(latest)
    return {
        "available": True,
        "source": _source_of(latest),
        "skills": [s for s in (vals.get("skills") or []) if isinstance(s, str)],
        "certificates": [c for c in (vals.get("certificates") or []) if isinstance(c, str)],
        "cities": [c for c in re_split(str(vals.get("expected_city") or "")) if c],
        "salary_text": str(vals.get("expected_salary") or ""),
        "education": str(vals.get("education") or ""),
        "needs_review_keys": latest.get("needs_review_keys") or [],
    }


def re_split(text: str) -> list[str]:
    import re
    return [x for x in re.split(r"[,，/、;；\s]+", text or "") if x]


def _resolve_latest(user_id: str, version_id: str | None, required: bool = True) -> dict | None:
    latest = resume_service.latest_parsed(user_id)
    if version_id:
        loaded = _load_version(user_id, version_id)
        if not loaded:
            raise ValueError("指定的简历版本不存在")
        latest = loaded
    if not latest and required:
        raise ValueError("还没有已解析的简历;请先上传简历")
    return latest


def _source_of(latest: dict) -> dict:
    return {"resume_id": latest["resume_id"], "resume_version_id": latest["version_id"],
            "resume_name": latest["resume_name"], "parse_status": latest["parse_status"]}


def _load_version(user_id: str, version_id: str) -> dict | None:
    conn = database.get_conn()
    row = conn.execute(
        "SELECT rv.id AS version_id, rv.parsed_json, rv.parse_status, r.id AS resume_id,"
        " r.name AS resume_name, r.profile_type, r.user_id"
        " FROM resume_versions rv JOIN resumes r ON r.id=rv.resume_id WHERE rv.id=?",
        (version_id,),
    ).fetchone()
    if not row or row["user_id"] != user_id:
        return None
    parsed = json.loads(row["parsed_json"] or "{}")
    return {
        "version_id": row["version_id"], "resume_id": row["resume_id"],
        "resume_name": row["resume_name"], "resume_profile_type": row["profile_type"],
        "parse_status": row["parse_status"], "fields": parsed.get("fields", {}),
        "needs_review_keys": parsed.get("needs_review_keys", []),
    }
