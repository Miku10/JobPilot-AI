"""个人竞争力服务(V1.3 CI-001~007)。

- 技能档案:标准技能 ID、熟练度、状态(PRD 5.2 状态表);
- 证据关联:工作/项目/文件/证书/自述,验证状态独立于用户确认;
- 目标岗位对照:命中能力、缺证据、待学习、可迁移;
- 用户纠错留审计(docs08 CI-T05)。
"""
from __future__ import annotations

import json

from ..db import database
from ..security import audit, sanitizer

SKILL_STATUSES = ("confirmed_with_evidence", "user_claimed", "pending_verification", "learning", "transferable")


def seed_skill_taxonomy() -> None:
    """技能词典基础版(docs08 A1):白领 + 蓝领,含同义词。"""
    conn = database.get_conn()
    now = database.utcnow()
    taxonomy = [
        # 白领技术
        ("Python", "tech", "white_collar", ["py"]),
        ("SQL", "tech", "white_collar", ["数据库", "mysql", "sqlite"]),
        ("Agent", "tech", "white_collar", ["智能体", "agent开发"]),
        ("大模型", "tech", "white_collar", ["llm", "大语言模型"]),
        ("产品设计", "business", "white_collar", ["产品规划", "需求分析"]),
        ("数据分析", "business", "white_collar", ["数据分析", "bi", "报表"]),
        ("项目管理", "business", "white_collar", ["pm", "项目交付"]),
        ("React", "tech", "white_collar", ["前端框架"]),
        ("TypeScript", "tech", "white_collar", ["ts"]),
        ("机器学习", "tech", "white_collar", ["ml", "深度学习"]),
        # 蓝领
        ("电工", "trade", "blue_collar", ["电气维修", "电路安装"]),
        ("低压电工证", "certificate", "blue_collar", ["低压证"]),
        ("焊工", "trade", "blue_collar", ["电焊", "气焊"]),
        ("焊工证", "certificate", "blue_collar", ["熔化焊接证"]),
        ("叉车", "trade", "blue_collar", ["叉车驾驶", "仓储搬运"]),
        ("叉车证", "certificate", "blue_collar", ["叉车操作证"]),
        ("安全作业", "safety", "blue_collar", ["安全生产", "高空作业"]),
        ("设备维修", "trade", "blue_collar", ["机修", "维护保养"]),
    ]
    for name, cat, scope, aliases in taxonomy:
        dup = conn.execute(
            "SELECT 1 FROM skill_taxonomy WHERE canonical_name=? AND category=? AND taxonomy_version='v1.3'",
            (name, cat),
        ).fetchone()
        if dup:
            continue
        conn.execute(
            "INSERT INTO skill_taxonomy (id, canonical_name, category, persona_scope, aliases_json,"
            " taxonomy_version, is_active, created_at) VALUES (?,?,?,?,?,?,1,?)",
            (sanitizer.new_id(), name, cat, scope, json.dumps(aliases, ensure_ascii=False), "v1.3", now),
        )
    conn.commit()


def _find_skill(identifier: str) -> dict | None:
    """按 ID/标准名/别名查找技能。"""
    conn = database.get_conn()
    row = conn.execute("SELECT * FROM skill_taxonomy WHERE id=?", (identifier,)).fetchone()
    if row:
        return dict(row)
    row = conn.execute("SELECT * FROM skill_taxonomy WHERE canonical_name=? AND is_active=1", (identifier,)).fetchone()
    if row:
        return dict(row)
    rows = conn.execute("SELECT * FROM skill_taxonomy WHERE is_active=1").fetchall()
    for r in rows:
        if identifier.lower() in [a.lower() for a in json.loads(r["aliases_json"] or "[]")]:
            return dict(r)
    return None


def list_skills(user_id: str) -> list[dict]:
    """个人技能档案(CI-001):含证据计数与状态。"""
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT cs.*, st.canonical_name, st.category, st.persona_scope FROM candidate_skills cs"
        " JOIN skill_taxonomy st ON st.id=cs.skill_id WHERE cs.user_id=? ORDER BY st.category, st.canonical_name",
        (user_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        ev = conn.execute(
            "SELECT COUNT(*) AS n, SUM(CASE WHEN verification_status='verified' THEN 1 ELSE 0 END) AS v"
            " FROM skill_evidence WHERE user_id=? AND skill_id=?",
            (user_id, d["skill_id"]),
        ).fetchone()
        d["evidence_count"] = ev["n"] or 0
        d["verified_count"] = ev["v"] or 0
        # 状态自动升级:有已验证证据 -> confirmed_with_evidence
        if d["verified_count"] and d["status"] in ("user_claimed", "pending_verification"):
            d["status"] = "confirmed_with_evidence"
        out.append(d)
    return out


def upsert_skill(user_id: str, payload: dict) -> dict:
    """新增/修正技能(CI-006):纠错留审计。"""
    skill = _find_skill(payload.get("skill") or "")
    if not skill:
        raise ValueError(f"技能词典中不存在 {payload.get('skill')};可先用标准名")
    status = payload.get("status") or "user_claimed"
    if status not in SKILL_STATUSES:
        raise ValueError("非法技能状态")
    conn = database.get_conn()
    existing = conn.execute("SELECT id FROM candidate_skills WHERE user_id=? AND skill_id=?",
                            (user_id, skill["id"])).fetchone()
    now = database.utcnow()
    if existing:
        conn.execute(
            "UPDATE candidate_skills SET self_level=?, status=?, last_used_at=?, notes=?, updated_at=? WHERE id=?",
            (payload.get("self_level"), status, payload.get("last_used_at"), payload.get("notes"), now, existing["id"]),
        )
        sid = existing["id"]
    else:
        sid = sanitizer.new_id()
        conn.execute(
            "INSERT INTO candidate_skills (id, user_id, skill_id, self_level, status, last_used_at, notes, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (sid, user_id, skill["id"], payload.get("self_level"), status,
             payload.get("last_used_at"), payload.get("notes"), now),
        )
    conn.commit()
    audit.log_action(user_id, "career.skill.upsert", "candidate_skill", sid,
                     detail=f"skill={skill['canonical_name']} status={status}", actor="user")
    return {"skill_id": skill["id"], "skill_name": skill["canonical_name"], "status": status}


def add_evidence(user_id: str, payload: dict) -> dict:
    """证据关联(CI-002)。"""
    skill = _find_skill(payload.get("skill") or "") if payload.get("skill") else None
    etype = payload.get("evidence_type")
    if etype not in ("work", "project", "file", "certificate", "user_statement"):
        raise ValueError("非法证据类型")
    if not payload.get("title"):
        raise ValueError("证据标题必填")
    eid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO skill_evidence (id, user_id, skill_id, evidence_type, title, description, file_ref,"
            " verification_status, user_confirmed_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (eid, user_id, skill["id"] if skill else None, etype, payload["title"],
             payload.get("description"), payload.get("file_ref"),
             "verified" if etype in ("certificate", "file") and payload.get("user_confirmed") else "pending",
             now if payload.get("user_confirmed") else None, now, now),
        )
    audit.log_action(user_id, "career.evidence.add", "skill_evidence", eid, actor="user")
    return {"evidence_id": eid, "skill": skill["canonical_name"] if skill else None,
            "verification_status": "verified" if etype in ("certificate", "file") and payload.get("user_confirmed") else "pending"}


def gap_analysis(user_id: str, payload: dict) -> dict:
    """目标岗位对照(CI-003):命中/缺证据/待学习/可迁移 + 映射依据。"""
    conn = database.get_conn()
    job_id = payload.get("job_id")
    if not job_id:
        raise ValueError("必须提供目标岗位 job_id")
    job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise ValueError("岗位不存在")
    job = dict(job)
    skills = list_skills(user_id)
    by_name = {s["canonical_name"]: s for s in skills}

    # 岗位要求词集合:标题+描述 + 结构化 requirements.skills
    req = json.loads(job["requirements_json"] or "{}")
    job_skills = set(req.get("skills") or [])
    text = job["title"] + " " + (job["description_text"] or "")
    taxonomy = conn.execute("SELECT * FROM skill_taxonomy WHERE is_active=1").fetchall()
    job_skill_ids = []
    for t in taxonomy:
        names = [t["canonical_name"]] + json.loads(t["aliases_json"] or "[]")
        if t["canonical_name"] in job_skills or any(n.lower() in text.lower() for n in names if len(n) >= 2):
            job_skill_ids.append(dict(t))

    hit, missing, transferable = [], [], []
    for t in job_skill_ids:
        mine = by_name.get(t["canonical_name"])
        if mine:
            entry = {
                "skill": t["canonical_name"],
                "my_status": mine["status"],
                "self_level": mine["self_level"],
                "evidence_count": mine["evidence_count"],
                "verified_count": mine["verified_count"],
                "mapping_basis": f"岗位原文/要求中出现「{t['canonical_name']}」;个人技能档案中存在",
            }
            if mine["status"] == "confirmed_with_evidence":
                hit.append(entry)
            elif mine["status"] == "learning":
                entry["note"] = "正在学习中,尚不可声明掌握"
                missing.append(entry)
            elif mine["status"] == "pending_verification":
                entry["note"] = "证据待核验,暂不能作为确定事实"
                missing.append(entry)
            else:
                entry["note"] = "有自述但缺独立材料;需补充证据后才能写入简历"
                missing.append(entry)
        else:
            missing.append({
                "skill": t["canonical_name"],
                "mapping_basis": f"岗位要求出现「{t['canonical_name']}」,个人档案未记录",
                "note": "待学习",
            })
    # 可迁移:个人有 evidence 的技能未直接出现在岗位中,但类别相关
    job_cats = {t["category"] for t in job_skill_ids}
    for s in skills:
        if s["canonical_name"] not in {t["canonical_name"] for t in job_skill_ids}:
            t_row = conn.execute("SELECT category FROM skill_taxonomy WHERE id=?", (s["skill_id"],)).fetchone()
            if t_row and t_row["category"] in job_cats and s["evidence_count"]:
                transferable.append({
                    "skill": s["canonical_name"],
                    "evidence_count": s["evidence_count"],
                    "note": "同类别技能;需说明原始场景,不可直接等同目标岗位经验",
                })

    ready = len(hit)
    total = max(1, len(job_skill_ids))
    readiness = round(ready / total * 100)
    result = {
        "target_job": {"id": job["id"], "title": job["title"], "company": job["company_name"],
                       "career_track": job["career_track"]},
        "readiness_score": readiness,
        "readiness_note": f"命中 {ready}/{total} 项岗位技能要求;分数基于本地技能档案与岗位原文匹配,不代表录用概率",
        "matched": hit,
        "gaps": missing,
        "transferable": transferable,
        "confidence": "medium" if len(job_skill_ids) >= 3 else "low",
    }
    gid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO career_gap_analyses (id, user_id, target_role_id, target_role_name, persona_scope,"
            " market_window_start, market_window_end, result_json, explanation, confidence, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (gid, user_id, job["id"], job["title"], job["career_track"] or "white_collar",
             None, None, json.dumps(result, ensure_ascii=False),
             result["readiness_note"], result["confidence"], now),
        )
    audit.log_action(user_id, "career.gap.analysis", "career_gap_analysis", gid, actor="user")
    result["analysis_id"] = gid
    return result


def list_gap_analyses(user_id: str, limit: int = 10) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT id, target_role_name, persona_scope, explanation, confidence, created_at"
        " FROM career_gap_analyses WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def career_profile_summary(user_id: str) -> dict:
    """竞争力总览(CI-005):技能分布、证据覆盖、解释。"""
    skills = list_skills(user_id)
    ev = database.get_conn().execute(
        "SELECT COUNT(*) AS n, SUM(CASE WHEN verification_status='verified' THEN 1 ELSE 0 END) AS v"
        " FROM skill_evidence WHERE user_id=?",
        (user_id,),
    ).fetchone()
    dist: dict[str, int] = {}
    for s in skills:
        dist[s["status"]] = dist.get(s["status"], 0) + 1
    return {
        "skills_total": len(skills),
        "status_distribution": dist,
        "evidence_total": ev["n"] or 0,
        "evidence_verified": ev["v"] or 0,
        "note": "技能自评不自动等于可引用的简历事实;证据覆盖决定可写状态",
    }
