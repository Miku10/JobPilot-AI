"""成长计划服务(V1.3 GP-001~007)。

- 从缺口生成计划草稿,用户确认后保存;
- 交付物+验收标准必填(GP-T02);
- 完成只能由用户确认,不按截止日期自动判定(GP-T03/T04);
- 完成后引导沉淀职业事实,不自动写简历(GP-T05/RW-009)。
"""
from __future__ import annotations

import json

from ..db import database
from ..security import audit, sanitizer

MILESTONE_STATUSES = ("todo", "doing", "blocked", "done", "archived")


def create_plan(user_id: str, payload: dict) -> dict:
    """创建成长计划(可带初始任务)。"""
    title = (payload.get("title") or "").strip()
    if not title:
        raise ValueError("计划名称必填")
    pid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO growth_plans (id, user_id, target_role_name, title, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (pid, user_id, payload.get("target_role_name"), title, "active", now, now),
        )
        for m in payload.get("milestones") or []:
            _insert_milestone(tx, pid, m, now)
    audit.log_action(user_id, "growth.plan.create", "growth_plan", pid, actor="user")
    return get_plan(pid, user_id)


def _insert_milestone(tx, plan_id: str, m: dict, now: str) -> str:
    """任务必须带交付物(GP-003);验收标准可待补充但需标注。"""
    if not (m.get("title") or "").strip():
        raise ValueError("任务标题必填")
    deliverable = (m.get("deliverable") or "").strip()
    if not deliverable:
        raise ValueError(f"任务「{m.get('title')}」缺少可验收交付物;请填写输出物或标注'待补充'")
    mid = sanitizer.new_id()
    tx.execute(
        "INSERT INTO growth_milestones (id, plan_id, skill_id, gap_analysis_id, title, rationale, deliverable,"
        " acceptance_criteria, estimated_effort, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (mid, plan_id, m.get("skill_id"), m.get("gap_analysis_id"), m["title"].strip(),
         m.get("rationale"), deliverable, m.get("acceptance_criteria") or "待补充",
         m.get("estimated_effort") or "待补充", m.get("status") or "todo", now, now),
    )
    return mid


def create_plan_from_gap(user_id: str, payload: dict) -> dict:
    """GP-001:从能力缺口分析生成计划草稿(用户确认后保存)。"""
    gap_id = payload.get("gap_analysis_id")
    conn = database.get_conn()
    gap = conn.execute("SELECT * FROM career_gap_analyses WHERE id=? AND user_id=?", (gap_id, user_id)).fetchone()
    if not gap:
        raise ValueError("差距分析不存在")
    result = json.loads(gap["result_json"])
    gaps = result.get("gaps") or []
    if not gaps:
        raise ValueError("该分析没有可执行的缺口;请先选择目标岗位")
    milestones = []
    for g in gaps[:5]:
        skill_name = g.get("skill") or ""
        note = g.get("note") or ""
        milestones.append({
            "title": f"补齐能力: {skill_name}",
            "rationale": f"目标岗位「{gap['target_role_name']}」要求 {skill_name};{note}。依据: {g.get('mapping_basis', '')}",
            "deliverable": f"{skill_name} 的实践作品 / 操作记录 / 证书材料(待你确认具体产出)",
            "acceptance_criteria": "待补充(请写明可检查的验收标准)",
            "estimated_effort": "待补充",
        })
    plan = {
        "title": f"成长计划: 通往「{gap['target_role_name']}」",
        "target_role_name": gap["target_role_name"],
        "milestones": milestones,
    }
    if payload.get("confirm"):
        return create_plan(user_id, plan)
    return {"draft": plan, "note": "草稿已生成;确认后请调用 confirm=true 保存"}


def get_plan(plan_id: str, user_id: str) -> dict | None:
    conn = database.get_conn()
    p = conn.execute("SELECT * FROM growth_plans WHERE id=? AND user_id=?", (plan_id, user_id)).fetchone()
    if not p:
        return None
    d = dict(p)
    d["milestones"] = [
        dict(m) for m in conn.execute(
            "SELECT * FROM growth_milestones WHERE plan_id=? ORDER BY created_at", (plan_id,)
        ).fetchall()
    ]
    return d


def list_plans(user_id: str) -> list[dict]:
    conn = database.get_conn()
    plans = [dict(p) for p in conn.execute(
        "SELECT * FROM growth_plans WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()]
    for p in plans:
        p["milestones"] = [
            dict(m) for m in conn.execute(
                "SELECT id, title, deliverable, acceptance_criteria, estimated_effort, status, completed_at,"
                " rationale, skill_id, created_at FROM growth_milestones WHERE plan_id=? ORDER BY created_at",
                (p["id"],),
            ).fetchall()
        ]
    return plans


def add_milestone(user_id: str, plan_id: str, payload: dict) -> dict:
    plan = get_plan(plan_id, user_id)
    if not plan:
        raise ValueError("计划不存在")
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        _insert_milestone(tx, plan_id, payload, now)
    audit.log_action(user_id, "growth.milestone.add", "growth_plan", plan_id, actor="user")
    return get_plan(plan_id, user_id)


def update_milestone(user_id: str, milestone_id: str, payload: dict) -> dict:
    """更新任务状态(GP-004:done 必须用户确认;系统不自动完成)。"""
    conn = database.get_conn()
    m = conn.execute(
        "SELECT gm.*, gp.user_id, gp.id AS plan_id FROM growth_milestones gm"
        " JOIN growth_plans gp ON gp.id=gm.plan_id WHERE gm.id=?",
        (milestone_id,),
    ).fetchone()
    if not m or m["user_id"] != user_id:
        raise ValueError("任务不存在")
    status = payload.get("status")
    if status and status not in MILESTONE_STATUSES:
        raise ValueError("非法任务状态")
    if status == "done" and not payload.get("user_confirmed"):
        raise ValueError("任务完成必须由用户确认(user_confirmed)")
    fields = {}
    if status:
        fields["status"] = status
    if status == "done":
        fields["completed_at"] = database.utcnow()
    for k in ("deliverable", "acceptance_criteria", "estimated_effort"):   # 表无 notes 列,写入会报 no such column
        if k in payload and payload[k]:
            fields[k] = payload[k]
    sets = ", ".join(f"{k}=?" for k in fields)
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(f"UPDATE growth_milestones SET {sets}, updated_at=? WHERE id=?",
                   (list(fields.values()) + [now, milestone_id]))
        tx.execute("UPDATE growth_plans SET updated_at=? WHERE id=?", (now, m["plan_id"]))
    audit.log_action(user_id, "growth.milestone.update", "growth_milestone", milestone_id,
                     detail=f"status={status}", actor="user")
    return get_plan(m["plan_id"], user_id)


def fact_from_milestone(user_id: str, milestone_id: str, payload: dict) -> dict:
    """GP-005/RW-009:任务完成后引导沉淀职业事实;仅生成 user_input 事实,待用户确认。"""
    conn = database.get_conn()
    m = conn.execute(
        "SELECT gm.*, gp.user_id FROM growth_milestones gm JOIN growth_plans gp ON gp.id=gm.plan_id WHERE gm.id=?",
        (milestone_id,),
    ).fetchone()
    if not m or m["user_id"] != user_id:
        raise ValueError("任务不存在")
    if m["status"] != "done":
        raise ValueError("任务完成后才能沉淀成果")
    content = (payload.get("content") or "").strip()
    if not content:
        raise ValueError("请描述成果事实(交付物、时间、职责、结果)")
    fid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO resume_facts (id, user_id, fact_type, content, source_type, source_ref,"
            " evidence_status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (fid, user_id, payload.get("fact_type") or "project", content, "growth_deliverable",
             f"growth_milestone:{milestone_id}", "user_claimed", now, now),
        )
    audit.log_action(user_id, "resume.fact.from_growth", "resume_fact", fid, actor="user")
    return {"fact_id": fid, "evidence_status": "user_claimed",
            "note": "事实已添加为用户自述;需补充材料并确认后才能作为确定事实进入简历"}
