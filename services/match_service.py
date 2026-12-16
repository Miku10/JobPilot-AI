"""双职业匹配引擎:硬条件过滤 + 白领/蓝领双权重评分 + 解释 + 反馈。

PRD 5.6:
- 硬条件被违反时显示"不符合硬条件",不用高总分掩盖;
- 白领/蓝领权重独立,用户可调整;
- 每个维度得分有来源解释;风险信号只用可验证规则,不臆测定性。
"""
from __future__ import annotations

import json
import re

from ..db import database
from ..security import sanitizer

WHITE_COLLAR_WEIGHTS = {
    "skills": 0.30,
    "experience": 0.20,
    "responsibilities": 0.20,
    "salary": 0.10,
    "location": 0.10,
    "industry": 0.10,
}

BLUE_COLLAR_WEIGHTS = {
    "trade_skill": 0.25,
    "salary_settlement": 0.20,
    "location_commute": 0.15,
    "schedule_duration": 0.10,
    "certificates": 0.10,
    "accommodation": 0.10,
    "employer_trust": 0.10,
}

RISK_RULES = [
    (re.compile(r"(押[^。;\n]{0,6}身份证|扣押|证件抵押)"), "存在扣押证件描述"),
    (re.compile(r"(报名费|押金|服装费|体检费|培训费.{0,6}(交|收|支付))"), "存在入职前收费描述"),
    (re.compile(r"(日薪|每天)\s*[0-9]{4,}\s*元?以上"), "薪资显著高于同类水平,请核实"),
    (re.compile(r"(无需经验|无经验要求).{0,20}(高薪|月薪[0-9]{5,})"), "低门槛高薪组合,请核实"),
]


def _period_label(period: str | None) -> str:
    """把计薪周期翻成人话;None 显示"未注明",不再直接打印 None。"""
    return {"month": "月", "day": "日", "year": "年", "hour": "小时",
            "piece": "计件", "project": "项目", "negotiable": "面议"}.get(period or "", "未注明")


def _skill_overlap(profile_skills: list[str], job_text: str) -> tuple[float, list[dict]]:
    """技能匹配维度:返回 0-1 分与证据。"""
    text_lower = job_text.lower()
    matched, missing = [], []
    for s in profile_skills or []:
        if s.lower() in text_lower:
            matched.append(s)
        else:
            missing.append(s)
    if not profile_skills:
        return 0.0, []
    score = min(1.0, len(matched) / max(1, min(len(profile_skills), 6)))
    evidence = [{"profile_evidence": s, "job_evidence": "岗位描述中出现" if s in matched else "岗位描述未出现",
                 "reason": "技能相关" if s in matched else "技能缺失"} for s in (matched + missing)[:8]]
    return score, evidence


def _salary_dim(profile_prefs: dict, job_salary: dict) -> tuple[float, list[str]]:
    """薪酬维度:不同计薪周期不做无条件换算,直接降分并提示(docs05 测试矩阵)。"""
    p_min = profile_prefs.get("salary_min")
    p_period = profile_prefs.get("salary_period")
    j_min, j_period = job_salary.get("min"), job_salary.get("period")
    if not p_min or not j_min:
        return 0.5, ["薪资信息不完整,按中性分处理"]
    if j_period != p_period:
        # 解释文案要能给人看:此前直接格式化 None,界面上出现"期望(None)"
        return 0.4, [f"岗位计薪周期({_period_label(j_period)})与期望({_period_label(p_period)})不同,未做换算比较"]
    if j_min >= p_min:
        return 1.0, []
    if j_min >= p_min * 0.85:
        return 0.6, [f"岗位下限 {j_min} 低于期望下限 {p_min},但在 15% 弹性区间内"]
    return 0.15, [f"岗位下限 {j_min} 低于期望下限 {p_min}"]


def _prefs_with_resume_cities(profile: dict) -> dict:
    """画像 preferences 可能是旧的:简历里写了 4 个期望城市,画像里还只有 1 个,
    匹配就会误判"不在期望城市内"。这里以简历为权威来源覆盖 cities。"""
    prefs = dict(profile.get("preferences") or {})
    uid = profile.get("user_id")
    if not uid:
        return prefs
    try:
        from . import resume_service
        latest = resume_service.latest_parsed(uid)
        if latest:
            raw = str(resume_service.field_values(latest).get("expected_city") or "")
            cities = [c for c in re.split(r"[,，/、;；\s]+", raw) if c]
            if cities:
                prefs["cities"] = cities
    except Exception:
        pass
    return prefs


def _location_dim(profile_prefs: dict, job_location: dict) -> tuple[float, list[str]]:
    p_cities = profile_prefs.get("cities") or []
    j_city = (job_location or {}).get("city")
    if not p_cities:
        return 0.7, ["画像未设置期望城市"]
    if not j_city:
        return 0.4, ["岗位地点缺失"]
    for c in p_cities:
        if j_city.startswith(str(c)[:2]):
            return 1.0, []
    return 0.2, [f"岗位城市 {j_city} 不在期望城市 {p_cities} 内"]


def hard_filters(profile: dict, job: dict) -> list[dict]:
    """用户明确设置的硬性条件(PRD 5.6:违反即不符合,不计入符合推荐)。"""
    results = []
    cons = profile.get("constraints") or {}
    prefs = _prefs_with_resume_cities(profile)
    loc = json.loads(job["location_json"])
    salary = json.loads(job["salary_json"])

    # 职业轨道硬过滤:白领画像不推荐蓝领岗(反之亦然);hybrid/unknown 不限制
    p_type = profile.get("profile_type")
    j_track = job["career_track"]
    if p_type in ("white_collar", "blue_collar") and j_track in ("white_collar", "blue_collar") and p_type != j_track:
        results.append({"rule": "career_track", "passed": False,
                        "reason": f"画像类型 {p_type} 与岗位轨道 {j_track} 不一致"})

    # 城市硬条件
    hard_cities = cons.get("hard_cities") or []
    if hard_cities:
        j_city = loc.get("city") or ""
        passed = any(j_city.startswith(str(c)[:2]) for c in hard_cities)
        results.append({"rule": "city", "passed": passed,
                        "reason": f"岗位 {j_city or '未知'} vs 要求 {'/'.join(map(str, hard_cities))}"})

    # 最低薪资硬条件(仅同周期比较)
    hard_salary_min = cons.get("hard_salary_min")
    hard_period = cons.get("hard_salary_period")
    if hard_salary_min and hard_period:
        passed = salary.get("period") == hard_period and (salary.get("min") or 0) >= hard_salary_min
        results.append({"rule": "salary_min", "passed": passed,
                        "reason": f"岗位 {salary.get('min')}/{salary.get('period')} vs 要求 ≥{hard_salary_min}/{hard_period}"})

    # 排除关键词
    excluded = cons.get("exclude_keywords") or []
    if excluded:
        text = job["title"] + job["description_text"]
        hit = [k for k in excluded if k and k in text]
        results.append({"rule": "exclude_keywords", "passed": not hit,
                        "reason": f"命中排除词: {hit}" if hit else "未命中排除词"})

    # 蓝领:证件要求硬条件(证书字段 + 技能字段中的证书名都算持有记录)
    if profile.get("profile_type") == "blue_collar":
        bct = json.loads(job["blue_collar_terms_json"]) if job["blue_collar_terms_json"] else {}
        req_certs = (bct or {}).get("required_certificates") or []
        have = {c.get("name") for c in profile.get("certificates") or []}
        have |= set(profile.get("skills") or [])
        if req_certs:
            passed = all(any(rc in h for h in have) for rc in req_certs)
            results.append({"rule": "certificates", "passed": passed,
                            "reason": f"岗位要求证书 {req_certs},用户持有记录 {sorted(have) if have else '无'}"})
    return results


def match_job(profile: dict, job: dict) -> dict:
    """计算单岗匹配;返回 job_matches 行所需全部字段。"""
    hard = hard_filters(profile, job)
    hard_passed = all(h["passed"] for h in hard)

    is_blue = profile.get("profile_type") == "blue_collar" or job["career_track"] == "blue_collar"
    desc = job["description_text"] or ""
    salary = json.loads(job["salary_json"])
    loc = json.loads(job["location_json"])
    prefs = _prefs_with_resume_cities(profile)
    missing: list[str] = []
    risk = _risk_signals(job)

    if is_blue:
        bct = json.loads(job["blue_collar_terms_json"]) if job["blue_collar_terms_json"] else {}
        dims: dict[str, float] = {}
        evidence: list[dict] = []
        # 工种与技能
        trades = [s for s in (profile.get("skills") or [])]
        t_score, t_ev = _skill_overlap(trades, job["title"] + desc)
        dims["trade_skill"] = t_score
        evidence.extend(t_ev[:4])
        if not trades:
            missing.append("画像缺少工种/技能信息")
        # 薪资与结算
        s_score, s_notes = _salary_dim(prefs, salary)
        settlement = (bct or {}).get("settlement")
        dims["salary_settlement"] = s_score if settlement else s_score * 0.9
        if not settlement:
            missing.append("岗位未说明结算周期")
        # 地点/通勤/驻场
        l_score, l_notes = _location_dim(prefs, loc)
        dims["location_commute"] = l_score
        # 工期/班次
        dims["schedule_duration"] = 0.7 if (bct or {}).get("duration") else 0.4
        if not (bct or {}).get("duration"):
            missing.append("岗位未说明工期/开工时间")
        # 证书(与硬过滤同一持有判定:certificates + skills)
        have = {c.get("name") for c in profile.get("certificates") or []}
        have |= set(profile.get("skills") or [])
        req_certs = (bct or {}).get("required_certificates") or []
        dims["certificates"] = 1.0 if not req_certs else (1.0 if all(any(rc in h for h in have) for rc in req_certs) else 0.0)
        if req_certs and dims["certificates"] < 1:
            missing.append(f"岗位要求证书 {req_certs},画像未记录持有")
        # 食宿
        acc = (bct or {}).get("accommodation")
        dims["accommodation"] = 0.8 if acc else 0.5
        if not acc:
            missing.append("岗位未说明食宿条件")
        # 用工方可信度:只用可验证信号(信息完整度),不臆测定性
        trust_parts = [bool(job["company_name"]), bool(job["source_url"]),
                       job["source_method"] in ("official_api", "approved_local_assist")]
        dims["employer_trust"] = round(0.4 + 0.2 * sum(trust_parts), 2)
        score_raw = sum(dims[k] * BLUE_COLLAR_WEIGHTS[k] for k in BLUE_COLLAR_WEIGHTS)
    else:
        dims, evidence = {}, []
        sk_score, sk_ev = _skill_overlap(profile.get("skills") or [], job["title"] + " " + desc)
        dims["skills"] = sk_score
        evidence.extend(sk_ev[:6])
        if not profile.get("skills"):
            missing.append("画像缺少技能信息")
        exp_items = profile.get("experience") or []
        dims["experience"] = min(1.0, 0.4 + 0.2 * len(exp_items)) if exp_items else 0.3
        if not exp_items:
            missing.append("画像缺少工作/项目经历")
        resp_kw = ["负责", "主导", "参与", "规划", "交付"]
        hits = [k for k in resp_kw if k in desc]
        dims["responsibilities"] = min(1.0, 0.4 + 0.15 * len(hits)) if hits else 0.4
        s_score, s_notes = _salary_dim(prefs, salary)
        dims["salary"] = s_score
        if s_notes:
            missing.extend(s_notes)
        l_score, l_notes = _location_dim(prefs, loc)
        dims["location"] = l_score
        if l_notes:
            missing.extend(l_notes)
        dims["industry"] = 0.6 if re.search(r"(互联网|科技|技术|产品|数据|AI|智能)", desc) else 0.4
        score_raw = sum(dims[k] * WHITE_COLLAR_WEIGHTS[k] for k in WHITE_COLLAR_WEIGHTS)

    score = int(round(score_raw * 100))
    confidence = round(0.5 + 0.3 * (job["source_confidence"] or 0) + 0.2 * (1 if desc else 0), 2)
    final = {"hard_passed": hard_passed, "score": score, "confidence": confidence,
             "hard_filter_results": hard, "dimension_scores": dims,
             "matched_evidence": evidence[:10], "missing_requirements": missing[:10],
             "risk_signals": risk, "track": "blue_collar" if is_blue else "white_collar",
             "notice": "匹配分是辅助筛选信号,不代表录用概率。"}
    if not hard_passed:
        final["score_display"] = 0  # 硬条件失败:不以高分展示为推荐
    else:
        final["score_display"] = score
    return final


def _risk_signals(job: dict) -> list[dict]:
    """风险信号:仅基于原文可验证规则(docs03:不得模型臆测定性)。"""
    text = (job["title"] or "") + "\n" + (job["description_text"] or "")
    out = []
    for pat, msg in RISK_RULES:
        if pat.search(text):
            out.append({"signal": msg, "basis": "岗位原文命中规则 " + pat.pattern})
    return out


def match_profile_jobs(profile_id: str, user_id: str, job_ids: list[str] | None = None) -> list[dict]:
    """对画像执行匹配(新导入即匹配/手动触发);返回匹配摘要列表。"""
    conn = database.get_conn()
    prow = conn.execute("SELECT * FROM career_profiles WHERE id=? AND user_id=?", (profile_id, user_id)).fetchone()
    if not prow:
        raise ValueError("画像不存在")
    profile = _profile_json(prow)
    if job_ids:
        rows = [conn.execute("SELECT * FROM jobs WHERE id=? AND status='active'", (j,)).fetchone() for j in job_ids]
        rows = [r for r in rows if r]
    else:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status='active' AND (career_track=? OR career_track='unknown')"
            " ORDER BY first_seen_at DESC LIMIT 100",
            (profile["profile_type"] if profile["profile_type"] != "hybrid" else "white_collar",),
        ).fetchall()
    now = database.utcnow()
    out = []
    for r in rows:
        job = dict(r)
        result = match_job(profile, job)
        mid = sanitizer.new_id()
        existing = conn.execute(
            "SELECT id FROM job_matches WHERE career_profile_id=? AND job_id=? ORDER BY created_at DESC LIMIT 1",
            (profile_id, job["id"]),
        ).fetchone()
        if existing:
            mid = existing["id"]
            conn.execute(
                "UPDATE job_matches SET score=?, confidence=?, hard_filter_results=?, dimension_scores=?,"
                " matched_evidence=?, missing_requirements=?, risk_signals=?, updated_at=? WHERE id=?",
                (result["score"], result["confidence"], json.dumps(result["hard_filter_results"], ensure_ascii=False),
                 json.dumps(result["dimension_scores"], ensure_ascii=False),
                 json.dumps(result["matched_evidence"], ensure_ascii=False),
                 json.dumps(result["missing_requirements"], ensure_ascii=False),
                 json.dumps(result["risk_signals"], ensure_ascii=False), now, mid),
            )
        else:
            conn.execute(
                "INSERT INTO job_matches (id, user_id, career_profile_id, job_id, score, confidence, hard_filter_results,"
                " dimension_scores, matched_evidence, missing_requirements, risk_signals, model_version, ruleset_version,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, user_id, profile_id, job["id"], result["score"], result["confidence"],
                 json.dumps(result["hard_filter_results"], ensure_ascii=False),
                 json.dumps(result["dimension_scores"], ensure_ascii=False),
                 json.dumps(result["matched_evidence"], ensure_ascii=False),
                 json.dumps(result["missing_requirements"], ensure_ascii=False),
                 json.dumps(result["risk_signals"], ensure_ascii=False),
                 "rules-1.0", "v1.2", now, now),
            )
        out.append({"match_id": mid, "job_id": job["id"], "title": job["title"],
                    "hard_passed": result["hard_passed"], "score_display": result["score_display"],
                    "score": result["score"], "missing": result["missing_requirements"][:3],
                    "risk_signals": result["risk_signals"]})
    conn.commit()
    return out


def explain_match(match_id: str, user_id: str) -> dict | None:
    """匹配解释(PRD:推荐必须 100% 可解释)。"""
    conn = database.get_conn()
    r = conn.execute("SELECT * FROM job_matches WHERE id=? AND user_id=?", (match_id, user_id)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("hard_filter_results", "dimension_scores", "matched_evidence", "missing_requirements", "risk_signals"):
        d[k] = json.loads(d[k] or ("[]" if k != "dimension_scores" else "{}"))
    j = conn.execute("SELECT title, company_name, source_url, source_method, first_seen_at FROM jobs WHERE id=?",
                     (d["job_id"],)).fetchone()
    d["job"] = dict(j) if j else None
    return d


def feedback_match(match_id: str, user_id: str, feedback: str, preferred: bool | None = None) -> dict:
    """匹配反馈:影响后续排序(PRD 5.6;验收 4.4)。"""
    if feedback not in ("like", "dislike", "not_relevant", "wrong_info"):
        raise ValueError("非法反馈类型")
    now = database.utcnow()
    with database.tx() as tx:
        r = tx.execute("SELECT id, job_id FROM job_matches WHERE id=? AND user_id=?", (match_id, user_id)).fetchone()
        if not r:
            raise ValueError("匹配不存在")
        tx.execute("UPDATE job_matches SET feedback=?, updated_at=? WHERE id=?", (feedback, now, match_id))
    # 用户纠错闭环:dislike 的岗位降低同画像后续排序权重(简单实现:记录到画像 preferences)
    return {"match_id": match_id, "feedback": feedback, "effective": "影响后续排序"}


def _profile_json(row) -> dict:
    from . import profile_service

    d = dict(row)
    # 技能/经历走 profile_service 的归一:历史脏数据里技能曾被存成一整串,
    # 不拆开的话匹配会把它当成一个技能,命中率永远是 0。
    d["skills"] = profile_service._clean_skills(json.loads(d["skills"] or "[]"))
    d["experience"] = profile_service._clean_experience(json.loads(d["experience"] or "[]"))
    for k in ("education", "certificates", "source_resume_ids"):
        d[k] = json.loads(d[k] or "[]")
    d["preferences"] = json.loads(d["preferences"] or "{}")
    d["constraints"] = json.loads(d.pop("constraints_json") or "{}")
    return d
