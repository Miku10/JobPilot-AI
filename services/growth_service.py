"""成长计划服务(V1.3 GP-001~007)。

- 从缺口生成计划草稿,用户确认后保存;
- 交付物+验收标准必填(GP-T02);
- 完成只能由用户确认,不按截止日期自动判定(GP-T03/T04);
- 完成后引导沉淀职业事实,不自动写简历(GP-T05/RW-009)。
"""
from __future__ import annotations

import json
import re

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
        " acceptance_criteria, estimated_effort, due_date, status, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (mid, plan_id, m.get("skill_id"), m.get("gap_analysis_id"), m["title"].strip(),
         m.get("rationale"), deliverable, m.get("acceptance_criteria") or "待补充",
         m.get("estimated_effort") or "待补充", _norm_date(m.get("due_date")),
         m.get("status") or "todo", now, now),
    )
    return mid


def _norm_date(value) -> str | None:
    """把用户输入的日期规整成 YYYY-MM-DD;空值返回 None。

    接受 '2026-03-31' / '2026/3/31' / '2026.3.31',其余一律视为非法(不猜)。
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", s)
    if not m:
        raise ValueError("目标日期格式应为 YYYY-MM-DD")
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        raise ValueError("目标日期不合法")
    return f"{y:04d}-{mo:02d}-{d:02d}"


def _today_utc_date() -> str:
    return database.utcnow()[:10]


def _with_overdue(m: dict) -> dict:
    """给任务加 overdue 标记:有目标日期、已过期、且尚未完成/归档。"""
    due = m.get("due_date")
    m["overdue"] = bool(due and due < _today_utc_date()
                        and m.get("status") not in ("done", "archived"))
    return m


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


# 技能 -> 具体练法。
# 用户明确说过:交付物/验收标准写"待补充"等于把设计问题丢给用户,毫无作用。
# 这里按技能给"两周内能做完、做完能写进简历"的具体任务;没收录的用通用兜底。
SKILL_PLAYBOOK = [
    (("python", "脚本"), {
        "deliverable": "用 Python 写一个真实用得到的运维小工具(如批量巡检/日志清理),放仓库并写 README",
        "acceptance": "说清它解决什么问题、输入输出是什么、异常怎么处理;能演示一次完整运行",
        "effort": "8-12 小时",
        "resume": "用 Python 实现 {skill} 相关自动化脚本,覆盖 N 台主机,把人工检查从 X 分钟降到 Y 秒",
    }),
    (("sql", "数据库"), {
        "deliverable": "针对一张真实业务表写 10 条分析查询(含至少 2 条窗口函数),输出一份结论清单",
        "acceptance": "每条查询能回答一个业务问题;能解释执行计划与索引选择",
        "effort": "6-8 小时",
        "resume": "用 SQL 完成 {skill} 业务分析,产出 10 条可复用查询,支撑 X 项运营决策",
    }),
    (("监控", "告警", "prometheus", "grafana"), {
        "deliverable": "给一个服务做 3 个 SLI 指标 + 2 条告警规则,并写一页值班处置手册",
        "acceptance": "能演示一次告警触发到处置闭环;指标口径写清楚",
        "effort": "10-16 小时",
        "resume": "为 X 个服务搭建 {skill} 体系(3 项 SLI + 2 条告警),故障平均发现时间从 X 分钟降到 Y 分钟",
    }),
    (("大模型", "llm", "agent", "rag"), {
        "deliverable": "用开源模型搭一个可用的内部工具(工单总结或知识问答),记录效果与失败案例",
        "acceptance": "有 10 条真实输入的效果对比;能说明提示词与检索策略的取舍",
        "effort": "12-20 小时",
        "resume": "基于 {skill} 实现 XX 内部工具,处理 N 条/天,人工整理时间减少 X%",
    }),
    (("elasticsearch", "es", "检索"), {
        "deliverable": "把一批真实日志导入 ES,写 5 条查询 + 一个看板,说明索引设计的取舍",
        "acceptance": "能解释 mapping 选择;查询在百万级数据上耗时可控",
        "effort": "10-14 小时",
        "resume": "用 {skill} 建成日志检索,支撑 X GB/天 数据的分钟级定位",
    }),
    (("kubernetes", "k8s", "容器", "docker"), {
        "deliverable": "把一个现成应用容器化并部署到 K8s,写清探针、资源限制与滚动更新配置",
        "acceptance": "能演示滚动更新不中断;资源与探针参数有依据",
        "effort": "12-16 小时",
        "resume": "用 {skill} 完成 XX 应用容器化与上线,发布耗时从 X 降到 Y,回滚 <1 分钟",
    }),
    (("linux", "shell", "运维"), {
        "deliverable": "写一套部署/巡检脚本(含回滚),在测试机跑通并留下执行日志",
        "acceptance": "幂等可重复执行;异常有明确退出码与日志",
        "effort": "8-12 小时",
        "resume": "用 {skill} 编写部署与巡检脚本,覆盖 X 台机器,发布人工步骤从 X 步降到 Y 步",
    }),
    (("redis", "mysql", "postgres"), {
        "deliverable": "定位一次真实慢查询并优化,保留优化前后的耗时与执行计划对比",
        "acceptance": "给出索引/查询改写依据;P95 耗时下降可量化",
        "effort": "6-10 小时",
        "resume": "优化 {skill} 慢查询,接口 P95 从 X ms 降到 Y ms",
    }),
    (("交互", "设计", "ui", "ux"), {
        "deliverable": "挑一个真实页面做 3 个可用性问题分析 + 改版草图",
        "acceptance": "每个问题有截图证据与改进前后对比",
        "effort": "8-12 小时",
        "resume": "完成 XX 页面 {skill} 改版,关键任务完成率从 X% 提升到 Y%",
    }),
]
DEFAULT_PLAYBOOK = {
    "deliverable": "做一个两周内能交付的最小项目(仓库或文档),把 {skill} 用在一个真实场景里",
    "acceptance": "能说清问题、你的做法、结果,以及如果重做会改什么",
    "effort": "10-16 小时",
    "resume": "用 {skill} 完成 XX 项目,解决 X 问题,带来 Y 结果(请替换成真实数字)",
}


def playbook_for(skill_name: str) -> dict:
    key = str(skill_name or "").lower()
    for words, item in SKILL_PLAYBOOK:
        if any(w in key for w in words):
            return item
    return DEFAULT_PLAYBOOK


def create_plan_from_market(user_id: str, payload: dict) -> dict:
    """按"市场真实要求 - 我已录入的技能"生成学习计划。

    用户反馈:原来的成长计划只是卡片展示,没有和职位需求挂钩。
    这里用市场技能信号算出缺口,每个任务都带"为什么学"的依据。
    """
    from datetime import date, timedelta

    from . import career_service, market_service

    window_days = int(payload.get("window_days") or 30)
    persona = payload.get("persona") or "white_collar"
    region = payload.get("region") or None
    trend = market_service.skill_trends(user_id, persona, region, window_days, 15)
    rows = trend.get("skills") or []
    if not rows:
        raise ValueError("市场样本不足:先在岗位发现里采集并同步一批岗位,再来生成计划")

    own = {str(s.get("canonical_name") or "").strip().lower()
           for s in career_service.list_skills(user_id)}
    # 只保留"和你能对上的岗位"里真正出现的技能。
    # 市场样本混着设计/产品岗,不筛就会让运维去补「交互设计」——用户明确说这没用。
    conn = database.get_conn()
    fitted = conn.execute(
        "SELECT j.description_text d FROM job_matches m JOIN jobs j ON j.id = m.job_id"
        " WHERE m.user_id=? AND m.score >= 60 ORDER BY m.score DESC LIMIT 40",
        (user_id,)).fetchall()
    corpus = "\n".join(str(r["d"] or "").lower() for r in fitted)
    gaps = []
    for r in rows:
        name = str(r.get("skill_name") or "").strip()
        if not name or name.lower() in own:
            continue
        if corpus and name.lower() not in corpus:
            continue          # 你能对上的岗位里没提到,就别占用两周工时
        gaps.append(r)
    gaps = gaps[:5]
    if not gaps and corpus:
        return {"ready": True, "draft": None,
                "note": "匹配到的岗位并没有额外要求你现在缺的技能,先去优化简历。"}
    if not gaps:
        return {"ready": True, "draft": None,
                "note": "市场前列的技能你都已录入,可以直接去优化简历。"}

    today = _today_utc_date()
    milestones = []
    for g in gaps:
        name = g.get("skill_name")
        demand = g.get("mention_rate_display") or ""
        pb = playbook_for(name)
        milestones.append({
            "title": f"补齐 {name}",
            "rationale": f"近 {window_days} 天有 {demand} 的岗位要求 {name},你还没有录入这项能力。"
                         f"做完这条可以直接写进简历:「{pb['resume'].format(skill=name)}」",
            "deliverable": pb["deliverable"].format(skill=name),
            "acceptance_criteria": pb["acceptance"].format(skill=name),
            "estimated_effort": pb["effort"],
            "due_date": (date.fromisoformat(today) + timedelta(days=30)).isoformat(),
        })
    plan = {"title": f"按市场缺口制定的学习计划(近 {window_days} 天)",
            "target_role_name": None, "milestones": milestones}
    if payload.get("confirm"):
        return create_plan(user_id, plan)
    return {"ready": False, "draft": plan,
            "gaps": [{"skill": g.get("skill_name"), "demand": g.get("mention_rate_display")} for g in gaps],
            "note": "草稿已生成;确认后保存为计划"}


def get_plan(plan_id: str, user_id: str) -> dict | None:
    conn = database.get_conn()
    p = conn.execute("SELECT * FROM growth_plans WHERE id=? AND user_id=?", (plan_id, user_id)).fetchone()
    if not p:
        return None
    d = dict(p)
    d["milestones"] = [
        _with_overdue(dict(m)) for m in conn.execute(
            "SELECT * FROM growth_milestones WHERE plan_id=? ORDER BY"
            " CASE WHEN due_date IS NULL THEN 1 ELSE 0 END, due_date, created_at", (plan_id,)
        ).fetchall()
    ]
    return d


def list_plans(user_id: str) -> list[dict]:
    conn = database.get_conn()
    plans = [dict(p) for p in conn.execute(
        "SELECT * FROM growth_plans WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()]
    for p in plans:
        p["milestones"] = [
            _with_overdue(dict(m)) for m in conn.execute(
                "SELECT id, title, deliverable, acceptance_criteria, estimated_effort, due_date, status,"
                " completed_at, rationale, skill_id, created_at FROM growth_milestones WHERE plan_id=?"
                " ORDER BY CASE WHEN due_date IS NULL THEN 1 ELSE 0 END, due_date, created_at",
                (p["id"],),
            ).fetchall()
        ]
        p["overdue_count"] = sum(1 for m in p["milestones"] if m["overdue"])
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
    # 可编辑字段:此前只能改交付物/验收/投入,标题写错了也改不了,
    # 生成时写死的"待补充"永远补不上。
    for k in ("deliverable", "acceptance_criteria", "estimated_effort", "title", "rationale"):
        if k in payload and payload[k] not in (None, ""):
            fields[k] = str(payload[k]).strip()
    if "due_date" in payload:
        # 允许显式清空(传空字符串 = 不设目标日期)
        fields["due_date"] = _norm_date(payload.get("due_date"))
    if not fields:
        raise ValueError("没有可更新的字段")
    sets = ", ".join(f"{k}=?" for k in fields)
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(f"UPDATE growth_milestones SET {sets}, updated_at=? WHERE id=?",
                   (list(fields.values()) + [now, milestone_id]))
        tx.execute("UPDATE growth_plans SET updated_at=? WHERE id=?", (now, m["plan_id"]))
    audit.log_action(user_id, "growth.milestone.update", "growth_milestone", milestone_id,
                     detail=f"status={status}", actor="user")
    return get_plan(m["plan_id"], user_id)


def _suggest_fact_content(m) -> str:
    """按任务本身起草一条事实,让用户在此基础上改,而不是面对空白框。

    此前"沉淀为事实"直接落库、用户看不到写了什么;现在先给草稿。
    """
    parts = [str(m["title"] or "").strip()]
    if m["deliverable"]:
        parts.append(f"交付物:{m['deliverable']}")
    acc = (m["acceptance_criteria"] or "").strip()
    if acc and acc != "待补充":
        parts.append(f"验收:{acc}")
    if m["completed_at"]:
        parts.append(f"完成于 {str(m['completed_at'])[:10]}")
    return ";".join(p for p in parts if p)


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

    suggested = _suggest_fact_content(m)
    if payload.get("preview"):
        # 预览:只返回草稿,不写库
        return {"preview": True, "suggested_content": suggested,
                "fact_type": payload.get("fact_type") or "project",
                "note": "以下是根据任务自动起草的;请改写成你自己的表述再确认。"}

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
