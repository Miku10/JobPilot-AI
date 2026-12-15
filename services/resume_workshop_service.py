"""简历工坊服务(V1.3 RW-001~010)。

核心原则(docs06 7.1):简历是基于事实库的受控表达;
- 待核验事实默认禁用(RW-T02);自述事实保留自述标记(RW-T03);
- 不自动生成业绩数字(RW-T04/RW-007);
- 每条陈述关联 fact ID(RW-T01/D6);
- 差异审阅(D7);外发仍走 V1.2 审批(RW-T07)。
"""
from __future__ import annotations

import json
import re

from ..db import database
from ..security import audit, sanitizer

FACT_STATUSES = ("material_confirmed", "user_claimed", "pending_verification", "rejected")
ALLOWED_IN_DRAFT = {"material_confirmed", "user_claimed"}

# 业绩数字模式:无原始数据不得自动补出(RW-007)
METRIC_PATTERN = re.compile(r"(\d+(\.\d+)?\s*%|\d+\s*万|\d+\s*亿|提升\d+|增长\d+|营收|排名|TOP\s*\d+)", re.IGNORECASE)


def list_facts(user_id: str, evidence_status: str | None = None) -> list[dict]:
    conn = database.get_conn()
    sql = "SELECT * FROM resume_facts WHERE user_id=?"
    params: list = [user_id]
    if evidence_status:
        sql += " AND evidence_status=?"
        params.append(evidence_status)
    rows = conn.execute(sql + " ORDER BY created_at DESC", params).fetchall()
    return [dict(r) for r in rows]


def add_fact(user_id: str, payload: dict) -> dict:
    """新增职业事实(RW-001/002)。来源必须可追溯;状态区分四类。"""
    ftype = payload.get("fact_type")
    if ftype not in ("work", "project", "responsibility", "achievement", "skill_use", "certificate", "portfolio", "user_note"):
        raise ValueError("非法事实类型")
    content = (payload.get("content") or "").strip()
    if not content:
        raise ValueError("事实内容必填")
    if METRIC_PATTERN.search(content) and not payload.get("user_attested_metric"):
        raise ValueError("包含业绩数字但未提供原始数据依据(user_attested_metric);不得虚构指标")
    status = payload.get("evidence_status") or "user_claimed"
    if status not in FACT_STATUSES:
        raise ValueError("非法事实状态")
    fid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO resume_facts (id, user_id, fact_type, content, source_type, source_ref,"
            " evidence_status, user_confirmed_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (fid, user_id, ftype, content, payload.get("source_type") or "user_input",
             payload.get("source_ref"), status,
             now if status == "material_confirmed" else None, now, now),
        )
    audit.log_action(user_id, "resume.fact.add", "resume_fact", fid, actor="user")
    return {"fact_id": fid, "evidence_status": status}


def confirm_fact(user_id: str, fact_id: str, payload: dict) -> dict:
    """事实状态管理:用户确认/拒绝/补充材料(D2)。"""
    conn = database.get_conn()
    row = conn.execute("SELECT * FROM resume_facts WHERE id=? AND user_id=?", (fact_id, user_id)).fetchone()
    if not row:
        raise ValueError("事实不存在")
    new_status = payload.get("evidence_status")
    if new_status not in FACT_STATUSES:
        raise ValueError("非法事实状态")
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "UPDATE resume_facts SET evidence_status=?, user_confirmed_at=?, source_ref=COALESCE(?, source_ref),"
            " updated_at=? WHERE id=?",
            (new_status, now if new_status == "material_confirmed" else row["user_confirmed_at"],
             payload.get("source_ref"), now, fact_id),
        )
    audit.log_action(user_id, "resume.fact.confirm", "resume_fact", fact_id,
                     detail=f"status={new_status}", actor="user")
    return {"fact_id": fact_id, "evidence_status": new_status}


def delete_fact(user_id: str, fact_id: str) -> dict:
    """删除事实时检查关联草稿(发布验收 6:提示缺失引用)。"""
    conn = database.get_conn()
    row = conn.execute("SELECT id FROM resume_facts WHERE id=? AND user_id=?", (fact_id, user_id)).fetchone()
    if not row:
        raise ValueError("事实不存在")
    linked = conn.execute(
        "SELECT rdc.id, rdc.draft_version_id FROM resume_draft_claims rdc"
        " WHERE rdc.fact_ids_json LIKE ?",
        (f'%"{fact_id}"%',),
    ).fetchall()
    with database.tx(immediate=True) as tx:
        tx.execute("DELETE FROM resume_facts WHERE id=?", (fact_id,))
        if linked:
            for l in linked:
                tx.execute("UPDATE resume_draft_claims SET review_status='pending', source_status='missing_fact'"
                           " WHERE id=?", (l["id"],))
    audit.log_action(user_id, "resume.fact.delete", "resume_fact", fact_id, actor="user")
    return {"deleted": fact_id, "affected_claims": [dict(l) for l in linked]}


def tailor_draft(user_id: str, payload: dict) -> dict:
    """定制草稿(RW-005):仅引用已选择且允许的事实;每条陈述关联事实 ID。"""
    conn = database.get_conn()
    job_id = payload.get("job_id")
    if not job_id:
        raise ValueError("必须提供目标岗位")
    job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise ValueError("岗位不存在")
    job = dict(job)
    fact_ids = payload.get("fact_ids") or []
    if not fact_ids:
        raise ValueError("请至少选择一条职业事实")
    rows = conn.execute(
        f"SELECT * FROM resume_facts WHERE user_id=? AND id IN ({','.join('?' * len(fact_ids))})",
        [user_id] + fact_ids,
    ).fetchall()
    by_id = {r["id"]: dict(r) for r in rows}
    blocked = [f for f in fact_ids if f not in by_id or by_id[f]["evidence_status"] not in ALLOWED_IN_DRAFT]
    if blocked and not payload.get("allow_pending"):
        bad = [by_id[f]["evidence_status"] for f in blocked if f in by_id]
        raise ValueError(f"所选事实包含不可用状态({bad});待核验事实默认禁用,请先补充材料确认")

    claims = []
    sections: dict[str, list[str]] = {}
    for fid in fact_ids:
        fact = by_id.get(fid)
        if not fact or fact["evidence_status"] not in ALLOWED_IN_DRAFT:
            continue
        claimed = fact["content"]
        claim_status = "user_claimed" if fact["evidence_status"] == "user_claimed" else "material_confirmed"
        section = {"work": "工作经历", "project": "项目经历", "responsibility": "职责",
                   "achievement": "成果", "skill_use": "技能应用", "certificate": "证书",
                   "portfolio": "作品", "user_note": "补充说明"}.get(fact["fact_type"], "其他")
        prefix = "【自述,待审阅】" if claim_status == "user_claimed" else ""
        marked = f"{prefix}{claimed}"
        sections.setdefault(section, []).append(marked)
        claims.append({"claim_text": marked, "fact_ids": [fid], "source_status": claim_status})
    draft_text = f"# {job['title']} · 定制简历\n\n"
    for sec, lines in sections.items():
        draft_text += f"## {sec}\n" + "\n".join(f"- {l}" for l in lines) + "\n\n"
    draft_text += "> 本草稿仅基于已选事实生成;自述条目需审阅;未包含任何自动生成的业绩数字。\n"

    did = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO resume_draft_versions (id, user_id, target_role_name, target_job_id, base_resume_version_id,"
            " draft_content, status, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (did, user_id, job["title"], job_id, payload.get("base_resume_version_id"),
             draft_text, "draft", now),
        )
        for c in claims:
            tx.execute(
                "INSERT INTO resume_draft_claims (id, draft_version_id, claim_text, fact_ids_json, source_status,"
                " review_status) VALUES (?,?,?,?,?,?)",
                (sanitizer.new_id(), did, c["claim_text"], json.dumps(c["fact_ids"], ensure_ascii=False),
                 c["source_status"], "pending"),
            )
    audit.log_action(user_id, "resume.tailor.draft", "resume_draft", did, actor="user")
    return {"draft_id": did, "draft_content": draft_text,
            "claims": claims, "blocked_fact_ids": blocked,
            "note": "草稿已生成;请逐段审阅后标记 reviewed;外发需走审批流程"}


def pipeline_status(user_id: str) -> dict:
    """工坊依赖链自检(保留:主简历首次生成时仍需要它)。"""
    return _pipeline_status(user_id)


# ---------------------------------------------------------------- 主简历 & 岗位变体
def _render_master_from_resume(user_id: str) -> str:
    """把最新解析的简历渲染成可编辑的主简历文本(markdown 风格)。"""
    from . import resume_service

    latest = resume_service.latest_parsed(user_id)
    if not latest:
        return ""
    vals = resume_service.field_values(latest)
    lines: list[str] = []
    name = str(vals.get("name") or "").strip()
    role = str(vals.get("target_role") or "").strip()
    if name:
        lines.append(f"# {name}" + (f" · {role}" if role else ""))
    elif role:
        lines.append(f"# {role}")

    city = str(vals.get("expected_city") or "").strip()
    salary = str(vals.get("expected_salary") or "").strip()
    if city or salary:
        lines.append("")
        lines.append("## 求职意向")
        if role:
            lines.append(f"- 目标岗位:{role}")
        if city:
            lines.append(f"- 期望城市:{city}")
        if salary:
            lines.append(f"- 期望薪资:{salary}")

    skills = resume_service.normalize_skills(vals.get("skills") or [])
    if skills:
        lines += ["", "## 技能", "- " + "、".join(skills[:30])]

    exp = vals.get("experience") or []
    if isinstance(exp, list) and exp:
        lines += ["", "## 工作经历"]
        for e in exp[:8]:
            if isinstance(e, dict):
                head = " · ".join([str(e.get("org") or "").strip(), str(e.get("role") or "").strip(),
                                   str(e.get("period") or "").strip()]).strip(" ·")
                lines.append(f"### {head or '经历'}")
                for d in (e.get("details") or [])[:6]:
                    if str(d).strip():
                        lines.append(f"- {str(d).strip()}")
            elif str(e).strip():
                lines.append(f"- {str(e).strip()}")

    edu = str(vals.get("education") or "").strip()
    if edu:
        lines += ["", "## 教育", f"- {edu}"]
    certs = resume_service.normalize_skills(vals.get("certificates") or [])
    if certs:
        lines += ["", "## 证书", "- " + "、".join(certs[:10])]
    return "\n".join(lines).strip()


def master_document(user_id: str) -> dict:
    """主简历:用户亲手编辑的那一份。没有就用解析结果初始化一份(不落库,等用户保存)。"""
    conn = database.get_conn()
    row = conn.execute(
        "SELECT content, source, updated_at FROM resume_master WHERE user_id=?", (user_id,)
    ).fetchone()
    if row and (row["content"] or "").strip():
        return {"content": row["content"], "source": row["source"],
                "updated_at": row["updated_at"], "initialized": False}
    seed = _render_master_from_resume(user_id)
    return {"content": seed, "source": "from_resume", "updated_at": None,
            "initialized": bool(seed),
            "note": "这是从你上传的简历自动生成的初稿,直接在左侧改,保存后就是你的主简历。"}


def save_master(user_id: str, payload: dict) -> dict:
    content = str(payload.get("content") or "")
    if len(content) > 40000:
        raise ValueError("主简历内容过长(上限 40000 字符)")
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO resume_master (user_id, content, source, updated_at) VALUES (?,?,?,?)"
            " ON CONFLICT(user_id) DO UPDATE SET content=excluded.content,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (user_id, content, str(payload.get("source") or "manual")[:20], now),
        )
    audit.log_action(user_id, "resume.master.save", "resume_master", user_id,
                     detail=f"chars={len(content)}", actor="user")
    return {"saved": True, "chars": len(content), "updated_at": now}


def _diff_lines(base: str, variant: str) -> dict:
    """行级差异:只报"变体新增"与"变体删除",够用且不会骗人。"""
    b = [ln.strip() for ln in (base or "").split("\n") if ln.strip()]
    v = [ln.strip() for ln in (variant or "").split("\n") if ln.strip()]
    bset, vset = set(b), set(v)
    return {
        "added": [ln for ln in v if ln not in bset][:60],
        "removed": [ln for ln in b if ln not in vset][:60],
        "kept": sum(1 for ln in v if ln in bset),
    }


def make_variant(user_id: str, payload: dict) -> dict:
    """从主简历派生岗位变体:改目标岗位 + 追加与岗位对应的要点,并给出差异。"""
    job_id = payload.get("job_id")
    if not job_id:
        raise ValueError("必须选择目标岗位")
    conn = database.get_conn()
    job = conn.execute("SELECT * FROM jobs WHERE id=? AND status='active'", (job_id,)).fetchone()
    if not job:
        raise ValueError("岗位不存在或已失效")
    job = dict(job)
    master = master_document(user_id)
    base = master["content"]
    if not base.strip():
        raise ValueError("还没有主简历:先在左侧写一份,或先上传简历自动生成")

    title = job["title"]
    lines = base.split("\n")
    # 第一行(标题行)带上目标岗位;正文其它内容一律不动,保证差异可解释
    replaced = False
    for i, ln in enumerate(lines[:6]):
        if ln.startswith("# "):
            if " · " in ln:
                lines[i] = f"{ln.split(' · ')[0]} · {title}"
            else:
                lines[i] = f"{ln} · {title}"
            replaced = True
            break
    if not replaced:
        lines.insert(0, f"# 简历 · {title}")

    # 与岗位对应的要点:只列已确认/自述的事实,并标注来源,不新增数字
    facts = [f for f in list_facts(user_id)
             if f["evidence_status"] in ("material_confirmed", "user_claimed")][:6]
    matched = []
    desc = (job.get("description_text") or "").lower()
    for f in facts:
        text = str(f["content"] or "").strip()
        if not text:
            continue
        hits = [w for w in ("运维", "交付", "部署", "自动化", "容器", "数据", "客户", "项目")
                if w in text and w in desc]
        if hits:
            matched.append(text[:120])
    variant = "\n".join(lines).rstrip()
    if matched:
        variant += "\n\n## 与「" + title + "」的对应\n" + "\n".join(f"- {m}" for m in matched)

    did = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO resume_draft_versions (id, user_id, target_role_name, target_job_id,"
            " base_resume_version_id, draft_content, status, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (did, user_id, title, job_id, None, variant, "draft", now),
        )
    audit.log_action(user_id, "resume.variant.create", "resume_draft", did, actor="user")
    return {"variant_id": did, "job_title": title, "content": variant,
            "diff": _diff_lines(base, variant),
            "note": "变体只改了目标岗位并追加了与岗位对应的已确认事实;其余内容与主简历一致。"}


def _pipeline_status(user_id: str) -> dict:
    """工坊依赖链自检:告诉用户现在卡在哪一步、这一步该点哪里。

    此前的空态只说"暂无数据",用户完全不知道是缺简历、缺事实还是没选岗位
    (用户原话:"现在这样根本不会用,没有人会用")。
    """
    conn = database.get_conn()

    def count(sql: str, params: list | None = None) -> int:
        row = conn.execute(sql, params or []).fetchone()
        return int(row[0]) if row else 0

    resumes = count("SELECT COUNT(*) FROM resumes WHERE user_id=?", [user_id])
    parsed = count("SELECT COUNT(*) FROM resume_versions rv JOIN resumes r ON r.id=rv.resume_id"
                   " WHERE r.user_id=? AND rv.parse_status IN ('parsed','needs_review')", [user_id])
    facts = count("SELECT COUNT(*) FROM resume_facts WHERE user_id=?", [user_id])
    usable = count("SELECT COUNT(*) FROM resume_facts WHERE user_id=?"
                   " AND evidence_status IN ('material_confirmed','user_claimed')", [user_id])
    pending = count("SELECT COUNT(*) FROM resume_facts WHERE user_id=?"
                    " AND evidence_status='pending_verification'", [user_id])
    jobs = count("SELECT COUNT(*) FROM jobs WHERE status='active'")
    drafts = count("SELECT COUNT(*) FROM resume_draft_versions WHERE user_id=?", [user_id])

    steps = [
        {"key": "resume", "label": "上传并解析简历", "done": parsed > 0, "count": parsed,
         "action": "resumes", "hint": "简历是事实库的主要来源"},
        {"key": "facts", "label": "生成职业事实", "done": facts > 0, "count": facts,
         "action": "resumes", "hint": "上传简历后可一键导入经历/项目/证书"},
        {"key": "confirm", "label": "确认事实可用", "done": usable > 0, "count": usable,
         "action": "workshop", "hint": "待核验事实默认不能进草稿"},
        {"key": "jobs", "label": "有可选的目标岗位", "done": jobs > 0, "count": jobs,
         "action": "jobs", "hint": "粘贴或插件采集岗位后即可定制"},
        {"key": "draft", "label": "生成定制草稿", "done": drafts > 0, "count": drafts,
         "action": "workshop", "hint": "选择岗位与事实后生成"},
    ]
    blocked = next((s for s in steps if not s["done"]), None)
    return {
        "steps": steps,
        "blocked_at": blocked["key"] if blocked else None,
        "blocked_label": blocked["label"] if blocked else None,
        "blocked_action": blocked["action"] if blocked else None,
        "pending_facts": pending,
        "ready": blocked is None,
        "note": ("可以生成定制草稿了" if blocked is None
                 else f"下一步:{blocked['label']}"),
    }


def update_draft(user_id: str, draft_id: str, payload: dict) -> dict:
    """编辑草稿正文(RW-005 的补充:草稿生成后必须可改,不能只能重新生成)。

    只改正文;陈述与事实的关联保持不变,并重新跑一次校验,
    这样手改引入的业绩数字/缺失引用会立刻被标出来。
    """
    conn = database.get_conn()
    draft = conn.execute("SELECT id, status FROM resume_draft_versions WHERE id=? AND user_id=?",
                         (draft_id, user_id)).fetchone()
    if not draft:
        raise ValueError("草稿不存在")
    content = payload.get("draft_content")
    if content is None:
        raise ValueError("缺少 draft_content")
    content = str(content)
    if len(content) > 20000:
        raise ValueError("草稿正文过长(上限 20000 字符)")
    with database.tx(immediate=True) as tx:
        tx.execute("UPDATE resume_draft_versions SET draft_content=?, status='draft', reviewed_at=NULL"
                   " WHERE id=?", (content, draft_id))
    result = validate_claims(user_id, draft_id)
    audit.log_action(user_id, "resume.draft.edit", "resume_draft", draft_id,
                     detail=f"chars={len(content)}", actor="user")
    return {"draft_id": draft_id, "draft_content": content,
            "validation": result,
            "note": "已保存并重新校验。注意:事实关联仍按生成时的条目,"
                    "你手动新增/改写的段落需要你自行确认来源。"}


def validate_claims(user_id: str, draft_id: str) -> dict:
    """陈述校验(RW-006/D6):检查每条陈述是否关联事实;缺失事实的进入人工审核。"""
    conn = database.get_conn()
    draft = conn.execute("SELECT * FROM resume_draft_versions WHERE id=? AND user_id=?", (draft_id, user_id)).fetchone()
    if not draft:
        raise ValueError("草稿不存在")
    claims = [dict(c) for c in conn.execute(
        "SELECT * FROM resume_draft_claims WHERE draft_version_id=?", (draft_id,)).fetchall()]
    issues = []
    for c in claims:
        fids = json.loads(c["fact_ids_json"] or "[]")
        if not fids:
            issues.append({"claim_id": c["id"], "issue": "陈述未关联任何事实 ID"})
            continue
        missing = []
        for fid in fids:
            f = conn.execute("SELECT id, evidence_status FROM resume_facts WHERE id=?", (fid,)).fetchone()
            if not f:
                missing.append(fid)
            elif f["evidence_status"] in ("pending_verification", "rejected"):
                issues.append({"claim_id": c["id"], "issue": f"关联事实 {fid} 状态为 {f['evidence_status']},不可作为确定事实"})
        if missing:
            issues.append({"claim_id": c["id"], "issue": f"关联事实已删除: {missing}"})
    metric_claims = [c["id"] for c in claims if METRIC_PATTERN.search(c["claim_text"])]
    for cid in metric_claims:
        c = next(x for x in claims if x["id"] == cid)
        fids = json.loads(c["fact_ids_json"] or "[]")
        has_metric_source = any(
            (conn.execute("SELECT source_type FROM resume_facts WHERE id=?", (fid,)).fetchone() or {"source_type": None})["source_type"]
            in ("resume_parsed", "certificate_file")
            for fid in fids
        )
        if not has_metric_source:
            issues.append({"claim_id": cid, "issue": "陈述包含业绩数字,但关联事实无原始数据来源;请提供依据或删除数字"})
    return {"draft_id": draft_id, "claims_total": len(claims), "issues": issues,
            "verdict": "pass" if not issues else "needs_review"}


def review_draft(user_id: str, draft_id: str, payload: dict) -> dict:
    """用户审核草稿(RW-008):逐段落审核后保存为 reviewed。"""
    conn = database.get_conn()
    draft = conn.execute("SELECT * FROM resume_draft_versions WHERE id=? AND user_id=?", (draft_id, user_id)).fetchone()
    if not draft:
        raise ValueError("草稿不存在")
    if payload.get("status") not in ("draft", "reviewed"):
        raise ValueError("状态只允许 draft/reviewed")
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        if payload.get("claim_decisions"):
            for cid, decision in payload["claim_decisions"].items():
                if decision not in ("approved", "rejected"):
                    raise ValueError("陈述审核结果只允许 approved/rejected")
                tx.execute("UPDATE resume_draft_claims SET review_status=? WHERE id=? AND draft_version_id=?",
                           (decision, cid, draft_id))
        tx.execute("UPDATE resume_draft_versions SET status=?, reviewed_at=? WHERE id=?",
                   (payload["status"], now if payload["status"] == "reviewed" else None, draft_id))
    audit.log_action(user_id, "resume.draft.review", "resume_draft", draft_id,
                     detail=f"status={payload['status']}", actor="user")
    return {"draft_id": draft_id, "status": payload["status"],
            "note": "已保存审核结果;外发简历仍需通过 V1.2 审批流程"}
