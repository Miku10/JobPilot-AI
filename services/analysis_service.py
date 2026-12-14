"""采集/导入之后的自动分析链(用户不点按钮)。

产品决策(2026-12-14,用户明确要求):
- 不再有「AI Agent」独立页面;数据进来后整条分析在后台自动跑完;
- 不再让用户单独管理「画像」:由简历自动派生成一条隐形记录,匹配直接用它;
- **规则结果绝不标成 AI 结果**。没配 AI 就如实写"规则统计",配了且调用成功才写"AI 解读"。

链路:画像(从简历派生) → 批量匹配 → Top 岗位差距 → 市场聚合 → 人话解读
每一步的结果都写进 analysis_runs.steps_json,界面据此显示"跑到哪一步、用了哪条引擎"。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from ..db import database
from ..security import sanitizer

log = logging.getLogger("jobpilot.analysis")

STEPS = ("profile", "match", "gap", "market", "insights")

# 差距分析最多算几个岗位:太多会拖慢采集后的响应,且用户也不会一次看十个
GAP_TOP_N = 3


# ---------------------------------------------------------------- 入队 / 查询
def enqueue(user_id: str, trigger: str, job_ids: list[str] | None = None,
            force: bool = False) -> str:
    """采集/导入后调用:把分析链排进后台队列,不阻塞请求。

    同一分钟内同一触发源只跑一次:连续采集 5 个岗位不该触发 5 条完整分析。
    用户手动点「重新分析」时传 force=True 绕过这个去重。
    """
    from ..worker import runner

    key = f"auto_analyze:{user_id}:{trigger}:{database.utcnow()[:16]}"
    if force:
        key = f"{key}:{sanitizer.new_trace_id()}"
    return runner.enqueue("auto_analyze",
                          {"user_id": user_id, "trigger": trigger,
                           "job_ids": job_ids or None},
                          priority=6, idempotency_key=key)


def latest_run(user_id: str) -> dict | None:
    rows = list_runs(user_id, limit=1)
    return rows[0] if rows else None


def list_runs(user_id: str, limit: int = 10) -> list[dict]:
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT * FROM analysis_runs WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["steps"] = json.loads(d.pop("steps_json") or "[]")
        d["summary"] = json.loads(d.pop("summary_json") or "{}")
        d["insights"] = _insights_for(d["id"])
        out.append(d)
    return out


def _insights_for(run_id: str) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT kind, subject, text, engine, model FROM analysis_insights"
        " WHERE run_id=? ORDER BY created_at", (run_id,)).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 主流程
def run(payload: dict) -> tuple[bool, str, str | None]:
    """worker 处理器入口(在线程里执行,可以同步阻塞)。"""
    user_id = payload.get("user_id") or ""
    trigger = payload.get("trigger") or "capture"
    job_ids = payload.get("job_ids") or None
    if not user_id:
        return False, "缺少 user_id", "BAD_PAYLOAD"

    run_id = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO analysis_runs (id, user_id, trigger, status, engine, steps_json,"
            " summary_json, started_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, user_id, trigger, "running", "rule", "[]", "{}", now, now),
        )

    steps: list[dict] = []
    summary: dict = {}
    failed = False

    def step(name: str, fn):
        """跑一步并记录耗时/结果;单步失败不拖垮整条链(采集后的分析不该全废)。"""
        nonlocal failed
        t0 = time.perf_counter()
        try:
            detail = fn()
            steps.append({"name": name, "status": "ok", "ms": int((time.perf_counter() - t0) * 1000),
                          "detail": detail if isinstance(detail, dict) else {"note": str(detail)}})
            return detail
        except Exception as e:  # noqa: BLE001 — 分析链必须容错
            log.warning("分析步骤 %s 失败: %s", name, e)
            failed = True
            steps.append({"name": name, "status": "failed", "ms": int((time.perf_counter() - t0) * 1000),
                          "detail": {"error": f"{type(e).__name__}: {e}"[:300]}})
            return None

    # 1) 画像:从简历自动派生,不再让用户单独创建/管理
    profile_box: dict = {}

    def _profile():
        profile_id, info = ensure_profile(user_id)
        profile_box["id"] = profile_id
        profile_box["info"] = info
        summary.update({"profile_status": info.get("status"),
                        "profile_title": info.get("title"),
                        "has_resume": bool(info.get("has_resume"))})
        return info

    step("profile", _profile)

    # 2) 批量匹配
    match_box: dict = {}

    def _match():
        from . import match_service

        pid = profile_box.get("id")
        if not pid:
            return {"skipped": "还没有可用画像:先上传简历,系统会自动建画像"}
        results = match_service.match_profile_jobs(pid, user_id, job_ids)
        match_box["results"] = results
        passed = [r for r in results if r["hard_passed"]]
        summary.update({"matched": len(results), "hard_passed": len(passed),
                        "top_score": max((r["score_display"] for r in passed), default=0)})
        return {"matched": len(results), "hard_passed": len(passed)}

    step("match", _match)

    # 3) Top 岗位差距分析
    gap_box: dict = {}

    def _gap():
        from . import career_service, resume_import_service

        # 差距分析读的是 candidate_skills,而那份档案只有手动点"从简历导入"才会写。
        # 既然分析已经全自动了,这一步也必须自动补齐,否则准备度永远是 0%,
        # 用户看到的全是"待补:Python/Agent/…",明明简历里就写着。
        imported = {"created": [], "unmatched": []}
        try:
            imported = resume_import_service.import_skills_from_resume(user_id)
        except ValueError as e:
            log.info("技能自动导入跳过: %s", e)

        results = sorted(match_box.get("results") or [],
                         key=lambda r: (r["hard_passed"], r["score_display"]), reverse=True)
        made = []
        for r in results[:GAP_TOP_N]:
            if not r["hard_passed"]:
                continue
            try:
                res = career_service.gap_analysis(user_id, {"job_id": r["job_id"]})
                made.append({"job_id": r["job_id"], "title": r["title"],
                             "readiness": res.get("readiness_score"),
                             "declared_covered": res.get("declared_covered", 0),
                             "requirement_total": res.get("requirement_total", 0),
                             "note": res.get("readiness_note"),
                             "gaps": [g.get("skill") for g in (res.get("gaps") or [])][:5]})
            except ValueError as e:
                log.info("差距分析跳过 %s: %s", r.get("title"), e)
        gap_box["made"] = made
        summary["gaps"] = made
        return {"analyses": len(made), "top": [m["title"] for m in made],
                "skills_imported": len(imported.get("created") or []),
                "skills_unmatched": (imported.get("unmatched") or [])[:8]}

    step("gap", _gap)

    # 4) 市场聚合(岗位库 → 观察记录 → 分布)
    market_box: dict = {}

    def _market():
        from . import market_service

        sync = market_service.sync_observations_from_jobs(user_id)
        persona = "blue_collar" if (profile_box.get("info") or {}).get("profile_type") == "blue_collar" \
            else "white_collar"
        overview = market_service.market_overview(user_id, persona, None, 30)
        skills = market_service.skill_trends(user_id, persona, None, 30, 10)
        market_box.update({"overview": overview, "skills": skills})
        # 样本数必须真实带进界面(硬约束:每张图都要显示样本数/周期/来源/局限)
        sample = overview.get("sample") or {}
        summary["market"] = {
            "observations": sync.get("observations_created"),
            "sample_jobs": sample.get("job_count") or 0,
            "unique_sources": sample.get("unique_sources") or 0,
            "signal_level": overview.get("signal_level"),
            "limitations": overview.get("limitations") or [],
            "window_days": 30,
        }
        return {"observations_created": sync.get("observations_created"),
                "jobs_seen": sync.get("jobs_seen")}

    step("market", _market)

    # 5) 人话解读:有 AI 才用 AI,没有就写规则说明并如实标注
    insights: list[dict] = []

    def _insights():
        nonlocal insights
        insights = _build_insights(user_id, summary, match_box, gap_box, market_box)
        return {"insights": len(insights),
                "engine_ai": sum(1 for i in insights if i["engine"] == "ai"),
                "engine_rule": sum(1 for i in insights if i["engine"] == "rule")}

    step("insights", _insights)

    engine = "rule"
    if any(i["engine"] == "ai" for i in insights):
        engine = "mixed" if any(i["engine"] == "rule" for i in insights) else "ai"

    now = database.utcnow()
    status = "partial" if failed and any(s["status"] == "ok" for s in steps) else \
        ("failed" if failed else "succeeded")
    with database.tx(immediate=True) as tx:
        tx.execute(
            "UPDATE analysis_runs SET status=?, engine=?, steps_json=?, summary_json=?,"
            " finished_at=? WHERE id=?",
            (status, engine, json.dumps(steps, ensure_ascii=False),
             json.dumps(summary, ensure_ascii=False), now, run_id),
        )
        for i in insights:
            tx.execute(
                "INSERT INTO analysis_insights (id, run_id, user_id, kind, subject, text, engine,"
                " model, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (sanitizer.new_id(), run_id, user_id, i["kind"], i.get("subject"),
                 i["text"][:1000], i["engine"], i.get("model"), now),
            )

    # 通过站内通知把结果告诉用户(采集完自动出现,不用去找)
    try:
        from . import progress_service

        if summary.get("hard_passed"):
            progress_service.push_notification(
                user_id, "analysis.done",
                {"title": "自动分析完成", "matched": summary.get("matched"),
                 "hard_passed": summary.get("hard_passed"), "top_score": summary.get("top_score"),
                 "engine": engine,
                 "notice": "分数是辅助筛选信号,不代表录用概率。"},
                dedupe_key=f"analysis:{user_id}:{database.utcnow()[:13]}")
    except Exception:  # noqa: BLE001 — 通知失败不该影响分析结果
        log.warning("分析完成通知写入失败", exc_info=True)

    detail = (f"分析完成:匹配 {summary.get('matched', 0)} 个岗位 /"
              f" 符合硬条件 {summary.get('hard_passed', 0)} 个 / 引擎 {engine}")
    return (not failed), detail, None if not failed else "ANALYSIS_PARTIAL"


# ---------------------------------------------------------------- 画像派生
def ensure_profile(user_id: str) -> tuple[str | None, dict]:
    """保证有一条可用画像:没有就从简历建,有就把简历新增内容并进去。

    合并规则(保守):只填补空缺、只做并集,**绝不删除或覆盖用户已有的偏好与约束**。
    用户已经不需要知道"画像"这个概念,但匹配仍然需要一条记录。
    """
    from . import profile_service

    draft = profile_service.draft_from_resume(user_id)
    existing = profile_service.list_profiles(user_id)

    if not draft.get("available"):
        if existing:
            return existing[0]["id"], {"status": "kept", "title": existing[0].get("title"),
                                       "profile_type": existing[0].get("profile_type"),
                                       "has_resume": False,
                                       "reason": "简历尚未解析,沿用已有画像"}
        return None, {"status": "skipped", "has_resume": False,
                      "reason": draft.get("reason") or "还没有可用的简历"}

    payload = {k: draft.get(k) for k in
               ("profile_type", "title", "summary", "skills", "certificates", "experience",
                "education", "preferences", "constraints", "source_resume_ids")}

    if not existing:
        created = profile_service.create_profile(user_id, payload)
        return created["id"], {"status": "created", "title": created.get("title"),
                               "profile_type": created.get("profile_type"),
                               "has_resume": True,
                               "reason": "已从简历自动创建(无需手工填写)"}

    base = existing[0]
    merged = _merge_profile(base, payload)
    if merged:
        profile_service.update_profile(base["id"], user_id, merged)
    return base["id"], {"status": "merged" if merged else "unchanged",
                        "title": base.get("title"), "profile_type": base.get("profile_type"),
                        "has_resume": True,
                        "changed_fields": sorted(merged.keys()),
                        "reason": "已把简历里的新内容并进画像"} if merged else \
        {"status": "unchanged", "title": base.get("title"),
         "profile_type": base.get("profile_type"), "has_resume": True,
         "reason": "画像已是最新,无需改动"}


def _merge_profile(base: dict, incoming: dict) -> dict:
    """返回需要写回的字段(空 dict 表示无需更新)。"""
    out: dict = {}

    old_skills = [s for s in (base.get("skills") or []) if isinstance(s, str)]
    new_skills = [s for s in (incoming.get("skills") or []) if isinstance(s, str)]
    merged_skills = list(dict.fromkeys(old_skills + new_skills))
    if merged_skills != old_skills:
        out["skills"] = merged_skills

    old_certs = base.get("certificates") or []
    old_names = {c.get("name") if isinstance(c, dict) else str(c) for c in old_certs}
    add = [c for c in (incoming.get("certificates") or [])
           if (c.get("name") if isinstance(c, dict) else str(c)) not in old_names]
    if add:
        out["certificates"] = list(old_certs) + add

    old_exp = base.get("experience") or []
    sig = lambda e: (e.get("org"), e.get("role"), e.get("period")) if isinstance(e, dict) else (str(e),)
    seen = {sig(e) for e in old_exp}
    add_exp = [e for e in (incoming.get("experience") or []) if sig(e) not in seen]
    if add_exp:
        out["experience"] = list(old_exp) + add_exp

    if not (base.get("education") or []) and (incoming.get("education") or []):
        out["education"] = incoming["education"]

    old_prefs = dict(base.get("preferences") or {})
    new_prefs = dict(incoming.get("preferences") or {})
    filled = {k: v for k, v in new_prefs.items()
              if old_prefs.get(k) in (None, "", [], {}) and v not in (None, "", [], {})}
    if filled:
        out["preferences"] = {**old_prefs, **filled}

    if not (base.get("source_resume_ids") or []) and (incoming.get("source_resume_ids") or []):
        out["source_resume_ids"] = incoming["source_resume_ids"]

    return out


# ---------------------------------------------------------------- 结论解读
def _build_insights(user_id: str, summary: dict, match_box: dict, gap_box: dict,
                    market_box: dict) -> list[dict]:
    """先组装规则结论,再尝试用 AI 把每条改写成一句人话。

    硬约束:AI 不得改变数字;解析失败就保留规则文案并把 engine 标成 rule。
    """
    items: list[dict] = []

    passed = [r for r in (match_box.get("results") or []) if r["hard_passed"]]
    passed.sort(key=lambda r: r["score_display"], reverse=True)
    for r in passed[:5]:
        miss = "、".join(r.get("missing") or []) or "无"
        items.append({"kind": "match", "subject": r["title"],
                      "text": f"「{r['title']}」匹配分 {r['score_display']},缺口:{miss}",
                      "engine": "rule"})

    for g in (gap_box.get("made") or [])[:3]:
        gaps = "、".join([x for x in (g.get("gaps") or []) if x]) or "暂无明显缺口"
        declared = g.get("declared_covered") or 0
        extra = f"(其中 {declared} 项你已在简历里写明,缺材料证明)" if declared else ""
        items.append({"kind": "gap", "subject": g["title"],
                      "text": f"「{g['title']}」有证据覆盖 {g['readiness']}%,待补:{gaps}{extra}",
                      "engine": "rule"})

    mk = summary.get("market") or {}
    if mk.get("sample_jobs"):
        items.append({"kind": "market", "subject": "薪资与技能分布",
                      "text": f"近 {mk.get('window_days')} 天样本 {mk['sample_jobs']} 条岗位,"
                              f"仅统计入库岗位,不代表全市场",
                      "engine": "rule"})

    if not items:
        items.append({"kind": "notice", "subject": "分析",
                      "text": "还没有可分析的岗位:先采集几个岗位或同步公开岗位,分析会自动重跑。",
                      "engine": "rule"})
        return items

    ai_texts = _ai_rewrite(user_id, items)
    if ai_texts:
        for idx, text in ai_texts.items():
            if 0 <= idx < len(items) and text:
                items[idx] = {**items[idx], "text": text, "engine": "ai",
                              "model": _ai_model()}
    return items


def _ai_model() -> str | None:
    from . import ai_config_service

    cfg = ai_config_service.get_config()
    return cfg.get("model") or None


def _ai_rewrite(user_id: str, items: list[dict]) -> dict[int, str]:
    """让 AI 给每条结论写一句解读;失败/未配置返回空 dict(调用方保留规则文案)。"""
    from . import ai_config_service

    cfg = ai_config_service.get_config()
    if not cfg.get("enabled") or not cfg.get("base_url") or not cfg.get("model"):
        return {}

    lines = [f"{i}. {it['text']}" for i, it in enumerate(items)]
    messages = [
        {"role": "system",
         "content": "你是求职数据分析助手。只解释给定结论的含义,不新增数字、不改写数字、"
                    "不预测录用结果、不做心理判断。每条一句中文,不超过 40 字。"},
        {"role": "user",
         "content": "结论列表:\n" + "\n".join(lines) +
                    '\n\n返回 JSON 数组,形如 [{"i":0,"text":"..."}],不要解释。'},
    ]
    try:
        raw = asyncio.run(ai_config_service.chat(messages, max_tokens=800, temperature=0.2))
    except Exception as e:  # noqa: BLE001 — AI 失败必须回退,不能中断分析
        log.warning("AI 解读调用失败: %s", e)
        return {}
    if not raw:
        return {}

    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return {}
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return {}

    out: dict[int, str] = {}
    for row in parsed:
        if not isinstance(row, dict):
            continue
        try:
            idx = int(row.get("i"))
        except (TypeError, ValueError):
            continue
        val = row.get("text")
        if isinstance(val, str) and val.strip():
            out[idx] = val.strip()[:80]
    return out
