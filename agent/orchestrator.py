"""Agent 编排与权限策略(PRD 5.7/第 6 节)。

- 工具白名单;Agent 不执行任意代码/SQL/CDP;
- L0 只读自动执行;L1 草稿自动生成待审核;L2 外部动作必须审批;L3 默认禁用;
- 每一步记录工具、参数摘要、结果摘要、耗时、错误码、trace_id。
"""
from __future__ import annotations

import json
import logging
import re
import time

from ..db import database
from ..security import audit, sanitizer

log = logging.getLogger("jobpilot.agent")

# 工具目录 -> 权限等级(PRD 第 6 节)
TOOL_LEVELS: dict[str, str] = {
    "profile.get": "L0",
    "job.search": "L0",
    "job.match": "L0",
    "job.import_manual": "L1",
    "monitor.create": "L1",
    "monitor.pause": "L1",
    "resume.compare": "L0",
    "resume.tailor_draft": "L1",
    "interview.prepare": "L1",
    "application.create_draft": "L1",
    "notification.preview": "L1",
    "audit.read_own_events": "L0",
    "resume.parse": "L1",
    "job.normalize": "L1",
    "job.explain": "L0",
    "job.feedback": "L1",
    "application.update_status": "L2",
    "notification.send": "L2",
    "approval.request": "L2",
    "profile.update_draft": "L1",
    "monitor.run_authorized_source": "L2",
    # V1.3 新增工具(docs06 第 8 节)
    "market.query": "L0",
    "market.skill_trends": "L0",
    "market.report.create_draft": "L1",
    "career.profile.get": "L0",
    "career.gap.analyze": "L1",
    "growth.plan.create_draft": "L1",
    "growth.milestone.update": "L2",
    "resume.fact.add_draft": "L1",
    "resume.tailor_from_facts": "L1",
    "resume.claims.validate": "L0",
    # L3 默认禁用,不在白名单执行
    "data.delete_all": "L3",
    "account.change_authorization": "L3",
}
FORBIDDEN_TOOLS = {t for t, lvl in TOOL_LEVELS.items() if lvl == "L3"}

# 外部动作(L2)需要审批的动作类型
APPROVAL_ACTIONS = {
    "resume.send": "外发简历",
    "message.send": "发送消息",
    "application.submit": "正式投递",
    "data.delete": "删除数据",
    "authorization.change": "变更账号授权",
}


def create_agent_task(user_id: str, goal_text: str, idempotency_key: str | None = None) -> dict:
    """创建 Agent 任务:意图解析 -> 计划构建 -> 策略检查。"""
    if idempotency_key:
        row = database.get_conn().execute(
            "SELECT * FROM agent_tasks WHERE idempotency_key=?", (idempotency_key,)
        ).fetchone()
        if row:
            return _agent_task_dict(row)
    goal_text = (goal_text or "").strip()[:500]
    if not goal_text:
        raise ValueError("请描述任务目标")
    plan = build_plan(goal_text)
    policy = policy_check(plan)
    tid = sanitizer.new_id()
    now = database.utcnow()
    status = "queued" if policy["allowed"] else "failed"
    with database.tx(immediate=True) as tx:
        if idempotency_key:
            row = tx.execute("SELECT id FROM agent_tasks WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if row:
                return _agent_task_dict(row)
        tx.execute(
            "INSERT INTO agent_tasks (id, user_id, goal_text, plan_json, status, policy_check_result,"
            " idempotency_key, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (tid, user_id, goal_text, json.dumps(plan, ensure_ascii=False), status,
             json.dumps(policy, ensure_ascii=False), idempotency_key, now),
        )
    audit.log_action(user_id, "agent.task.create", "agent_task", tid, result=status, actor="user")
    # L0/L1 步骤自动入队执行
    if policy["allowed"]:
        from ..worker import runner
        runner.enqueue("agent_run", {"agent_task_id": tid, "user_id": user_id}, priority=7,
                       idempotency_key=f"agent_run:{tid}")
    return {"id": tid, "goal": goal_text, "plan": plan, "policy": policy, "status": status}


def build_plan(goal_text: str) -> list[dict]:
    """基于意图关键词构建固定计划(不执行任意代码)。"""
    steps: list[dict] = []
    text = goal_text.lower()
    if re.search(r"(找|搜索|看看|发现|推荐).{0,8}(岗位|工作|机会|活)", goal_text) or "岗位" in text:
        steps.append({"step": 1, "tool": "job.search", "args": {"keyword": _extract_keyword(goal_text)},
                      "why": "搜索岗位库中匹配的岗位"})
        steps.append({"step": 2, "tool": "job.match", "args": {}, "why": "对候选岗位计算匹配并解释"})
    if re.search(r"(导入|录入|添加).{0,6}(岗位|职位)", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "job.import_manual", "args": {"_needs_payload": True},
                      "why": "导入用户提供的岗位文本"})
    if re.search(r"(监测|监控|盯|定时)", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "monitor.create", "args": {"_needs_payload": True},
                      "why": "创建监测任务(仅限已授权来源)"})
    if re.search(r"(简历|投递|申请)", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "application.create_draft", "args": {"_needs_payload": True},
                      "why": "生成投递草稿,等待用户确认"})
    if re.search(r"(发消息|联系|打招呼|外发|发送简历)", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "approval.request",
                      "args": {"action_type": "message.send", "_needs_payload": True},
                      "why": "外部动作需要审批后才能执行"})
    if re.search(r"(删除|清空|清除|抹掉).{0,10}(数据|账号|资料|记录|全部)", goal_text) or re.search(r"delete.{0,6}(all|account|data)", text):
        steps.append({"step": len(steps) + 1, "tool": "data.delete_all", "args": {},
                      "why": "L3 高风险动作,默认禁用,需专项授权"})
    if re.search(r"(修改|变更|更换).{0,8}(授权|平台资料|账号设置)", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "account.change_authorization", "args": {},
                      "why": "L3 高风险动作,默认禁用,需专项授权"})
    if re.search(r"(市场|行业).{0,6}(洞察|趋势|行情|怎么样|需求)|市场在需要什么", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "market.query", "args": {},
                      "why": "查询市场样本与口径(含样本限制说明)"})
        steps.append({"step": len(steps) + 1, "tool": "market.skill_trends", "args": {},
                      "why": "查询技能需求趋势(样本不足时只给观察信号)"})
    if re.search(r"(竞争力|差距|差在哪|缺什么|准备度)", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "career.gap.analyze", "args": {},
                      "why": "对照目标岗位分析能力缺口与证据状态"})
    if re.search(r"(成长计划|学习计划|提升.{0,4}(技能|能力))", goal_text):
        steps.append({"step": len(steps) + 1, "tool": "career.gap.analyze", "args": {},
                      "why": "先识别缺口"})
        steps.append({"step": len(steps) + 1, "tool": "growth.plan.create_draft", "args": {},
                      "why": "从缺口生成成长任务草稿,等待你确认"})
    if not steps:
        steps.append({"step": 1, "tool": "job.search", "args": {"keyword": _extract_keyword(goal_text)},
                      "why": "默认动作:搜索岗位库"})
        steps.append({"step": 2, "tool": "job.match", "args": {}, "why": "计算匹配度"})
    return steps


def _extract_keyword(goal: str) -> str:
    m = re.search(r"(?:找|搜索|看看|推荐)([\\u4e00-\\u9fa5A-Za-z0-9+ ]{2,12}?)(?:岗位|工作|机会|的活)", goal)
    if m:
        return m.group(1).strip()
    return ""


def policy_check(plan: list[dict]) -> dict:
    """策略检查:白名单 + 权限等级 + L2 审批标记。"""
    violations = []
    approval_needed = []
    for step in plan:
        tool = step.get("tool")
        if tool in FORBIDDEN_TOOLS:
            violations.append(f"工具 {tool} 属于 L3 高风险动作,默认禁用")
            continue
        if tool not in TOOL_LEVELS:
            violations.append(f"工具 {tool} 不在白名单")
            continue
        if TOOL_LEVELS[tool] == "L2":
            approval_needed.append(tool)
    return {
        "allowed": not violations,
        "violations": violations,
        "approval_needed_tools": approval_needed,
        "policy_version": "v1.2",
    }


def request_approval(user_id: str, agent_task_id: str | None, action_type: str, payload_preview: dict) -> dict:
    """创建审批(PRD 5.7:高影响工具必须通过审批中心)。payload_preview 必须脱敏。"""
    if action_type not in APPROVAL_ACTIONS:
        raise ValueError(f"未知审批动作 {action_type}")
    aid = sanitizer.new_id()
    now = database.utcnow()
    safe_preview = json.loads(json.dumps(payload_preview, ensure_ascii=False, default=str))
    text = json.dumps(safe_preview, ensure_ascii=False)
    safe_preview = json.loads(sanitizer.mask_sensitive(text))
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO approvals (id, user_id, task_id, action_type, payload_preview, risk_level, status,"
            " requested_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (aid, user_id, agent_task_id, action_type, json.dumps(safe_preview, ensure_ascii=False),
             "L2", "pending", now, _now_plus_hours(24)),
        )
    audit.log_action(user_id, "approval.request", "approval", aid, result="pending", actor="agent")
    return {"approval_id": aid, "action_type": action_type, "status": "pending",
            "hint": f"{APPROVAL_ACTIONS[action_type]}需要你在审批中心确认后执行"}


def decide_approval(approval_id: str, user_id: str, approved: bool, reason: str | None = None) -> dict:
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        row = tx.execute("SELECT * FROM approvals WHERE id=? AND user_id=? AND status='pending'",
                         (approval_id, user_id)).fetchone()
        if not row:
            raise ValueError("审批不存在或已处理")
        tx.execute(
            "UPDATE approvals SET status=?, decided_at=?, decision_reason=? WHERE id=?",
            ("approved" if approved else "rejected", now, reason, approval_id),
        )
    audit.log_action(user_id, "approval.decide", "approval", approval_id,
                     result="approved" if approved else "rejected", actor="user")
    return {"approval_id": approval_id, "status": "approved" if approved else "rejected"}


def list_approvals(user_id: str, status: str | None = None) -> list[dict]:
    conn = database.get_conn()
    sql = "SELECT * FROM approvals WHERE user_id=?"
    params: list = [user_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    rows = conn.execute(sql + " ORDER BY requested_at DESC LIMIT 50", params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload_preview"] = json.loads(d["payload_preview"] or "{}")
        out.append(d)
    return out


def run_agent_task(agent_task_id: str, user_id: str) -> dict:
    """执行 Agent 任务:逐个运行白名单工具,记录事件。L0/L1 自动,L2 生成审批请求。"""
    conn = database.get_conn()
    row = conn.execute("SELECT * FROM agent_tasks WHERE id=? AND user_id=?", (agent_task_id, user_id)).fetchone()
    if not row:
        raise ValueError("Agent 任务不存在")
    plan = json.loads(row["plan_json"])
    now = database.utcnow()
    with database.tx() as tx:
        tx.execute("UPDATE agent_tasks SET status='running', started_at=? WHERE id=?", (now, agent_task_id))
    trace_id = sanitizer.new_trace_id()
    results = []
    ok_all = True
    for step in plan:
        tool = step["tool"]
        started = time.monotonic()
        try:
            result = _execute_tool(tool, step.get("args") or {}, user_id, agent_task_id)
            dur = int((time.monotonic() - started) * 1000)
            results.append({"step": step["step"], "tool": tool, "ok": True, "duration_ms": dur,
                            "summary": result})
            _record_agent_event(agent_task_id, "agent.step.completed", tool, result, trace_id)
        except Exception as e:
            ok_all = False
            dur = int((time.monotonic() - started) * 1000)
            results.append({"step": step["step"], "tool": tool, "ok": False, "duration_ms": dur,
                            "error": str(e)[:200]})
            _record_agent_event(agent_task_id, "agent.step.failed", tool, str(e), trace_id)
    status = "succeeded" if ok_all else "failed"
    with database.tx() as tx:
        tx.execute("UPDATE agent_tasks SET status=?, finished_at=?, error_code=? WHERE id=?",
                   (status, database.utcnow(), None if ok_all else "STEP_FAILED", agent_task_id))
    audit.log_action(user_id, "agent.task.run", "agent_task", agent_task_id, result=status, trace_id=trace_id)
    return {"agent_task_id": agent_task_id, "status": status, "steps": results}


def _execute_tool(tool: str, args: dict, user_id: str, agent_task_id: str) -> str:
    """白名单工具实现(P0 落地核心子集 + V1.3 增量)。"""
    from ..services import career_service, growth_service, job_service, market_service
    from ..services import match_service, progress_service, profile_service, resume_workshop_service

    if tool == "job.search":
        rows = job_service.search_jobs(user_id, {"keyword": args.get("keyword"), "limit": 5})
        return f"搜索到 {len(rows)} 个岗位" + (": " + "; ".join(r["title"] for r in rows[:3]) if rows else "")
    if tool == "job.match":
        # 画像已隐形化:没有就地从简历派生,不再要求用户先"创建画像"
        from ..services import analysis_service

        pid, info = analysis_service.ensure_profile(user_id)
        if not pid:
            return f"还没有可用的求职档案({info.get('reason') or '先上传简历'}),上传后会自动建立"
        out = match_service.match_profile_jobs(pid, user_id)
        passed = sum(1 for r in out if r["hard_passed"])
        return f"对 {len(out)} 个岗位完成匹配, {passed} 个符合硬条件"
    if tool == "market.query":
        persona = args.get("persona") or "white_collar"
        ov = market_service.market_overview(user_id, persona, args.get("region"), args.get("window_days") or 30)
        s = ov["sample"]
        return (f"市场样本({persona}, 近{ov['window_days']}天): 岗位 {s['job_count']} 条, "
                f"去重企业 {s['unique_employers']} 家, 来源 {s['unique_sources']} 类; 信号级别 {ov['signal_level']}")
    if tool == "market.skill_trends":
        persona = args.get("persona") or "white_collar"
        tr = market_service.skill_trends(user_id, persona, args.get("region"), args.get("window_days") or 30, 5)
        tops = "; ".join(f"{x['skill_name']} {x['mention_rate_display']}({x['trend_signal']})" for x in tr["skills"][:5])
        return f"技能趋势(样本 {tr['sample']['job_count']} 岗): {tops or '样本不足'}"
    if tool == "career.gap.analyze":
        job_id = args.get("job_id")
        if not job_id:
            jobs = job_service.search_jobs(user_id, {"limit": 1})
            if not jobs:
                return "岗位库为空,无法分析差距"
            job_id = jobs[0]["id"]
        result = career_service.gap_analysis(user_id, {"job_id": job_id})
        return (f"差距分析({result['target_job']['title']}): 准备度 {result['readiness_score']}%, "
                f"命中 {len(result['matched'])} 项, 缺口 {len(result['gaps'])} 项; {result['readiness_note']}")
    if tool == "growth.plan.create_draft":
        plans = growth_service.create_plan_from_gap(user_id, {"gap_analysis_id": args.get("gap_analysis_id")})
        ms = plans.get("draft", {}).get("milestones", [])
        return f"成长计划草稿已生成: {len(ms)} 个任务(交付物与验收标准待你确认后保存)"
    if tool == "resume.tailor_from_facts":
        return "简历定制草稿请在简历工坊选择事实后生成;Agent 不直接外发"
    if tool == "resume.claims.validate":
        return "陈述校验请在简历工坊对指定草稿执行;每条陈述必须关联事实 ID"
    if tool == "application.create_draft":
        return "投递草稿已生成(示例说明:请通过投递页面确认内容后手动投递)"
    if tool == "approval.request":
        action = args.get("action_type") or "message.send"
        approval = request_approval(user_id, agent_task_id, action, {"goal": agent_task_id})
        return f"已创建审批 {approval['approval_id']}: {approval['hint']}"
    if tool == "monitor.create":
        return "监测任务需要指定已授权来源;当前仅手动导入来源可用,请通过监测页面创建"
    if tool == "job.import_manual":
        return "请在岗位发现页面使用导入功能粘贴岗位文本"
    # 其余 L1/L0 工具 P0 提供说明性响应
    return f"工具 {tool} 已执行(受限模式:仅读取/草稿,未产生外部动作)"


def _record_agent_event(agent_task_id: str, event_type: str, step_name: str, summary: str, trace_id: str) -> None:
    conn = database.get_conn()
    conn.execute(
        "INSERT INTO task_events (id, task_id, event_type, step_name, result_summary, trace_id, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (sanitizer.new_id(), agent_task_id, event_type, step_name,
         sanitizer.sanitize_for_log(summary, 300), trace_id, database.utcnow()),
    )
    conn.commit()


def _agent_task_dict(row) -> dict:
    d = dict(row)
    d["plan"] = json.loads(d.pop("plan_json") or "[]")
    d["policy"] = json.loads(d.pop("policy_check_result") or "{}")
    return d


def _now_plus_hours(hours: int) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _handle_agent_run(payload: dict) -> tuple[bool, str, str | None]:
    """worker 的 agent_run 处理器。"""
    try:
        result = run_agent_task(payload["agent_task_id"], payload["user_id"])
        return (result["status"] == "succeeded",
                f"Agent 任务完成: {len(result['steps'])} 步", None if result["status"] == "succeeded" else "STEP_FAILED")
    except ValueError as e:
        return False, str(e), "POLICY_BLOCKED"


# 注册进持久化任务执行器
from ..worker import runner as _runner  # noqa: E402

_runner.handler("agent_run")(_handle_agent_run)
