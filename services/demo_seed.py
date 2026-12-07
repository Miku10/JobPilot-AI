"""演示种子数据(PRD 8.1/验收 4.1:演示数据统一标记 DEMO,不冒充真实岗位)。"""
from __future__ import annotations

import json

from ..db import database
from ..security import sanitizer

DEMO_JOBS = [
    {
        "title": "AI 产品经理", "company_name": "示例科技（演示）", "career_track": "white_collar",
        "city": "深圳市", "salary_text": "18K-28K", "period": "month",
        "description": "岗位：AI 产品经理；地点：深圳；薪资：18K-28K/月。\n职责：负责智能体产品规划与交付，主导 Agent 工作流产品设计。\n要求：3-5年经验，熟悉 AI 应用、Agent、产品设计，本科及以上。",
        "source_url": None,
    },
    {
        "title": "高级前端工程师", "company_name": "示例网络（演示）", "career_track": "white_collar",
        "city": "杭州市", "salary_text": "25K-35K", "period": "month",
        "description": "岗位：高级前端工程师；地点：杭州；薪资：25K-35K/月。\n职责：负责 Web 端架构设计与核心功能开发，参与技术方案评审。\n要求：熟悉 React、TypeScript、工程化，5 年以上经验。",
        "source_url": None,
    },
    {
        "title": "数据分析师", "company_name": "示例数据（演示）", "career_track": "white_collar",
        "city": "上海市", "salary_text": "15K-22K", "period": "month",
        "description": "岗位：数据分析师；地点：上海；薪资：15K-22K/月。\n职责：负责业务数据分析、报表搭建与 A/B 实验评估。\n要求：熟练 SQL、Python、数据分析，2 年以上经验。",
        "source_url": None,
    },
    {
        "title": "持证电工（工地）", "company_name": "示例工程队（演示）", "career_track": "blue_collar",
        "city": "东莞市", "salary_text": "350-450 元/天", "period": "day",
        "description": "岗位：持证电工；地点：东莞工地；薪资：350-450 元/天。\n工期：3 个月，随时开工。\n要求：低压电工证，3 年以上工地经验。包吃包住，按月结算。",
        "source_url": None,
        "blue_collar_terms": {"duration": "3 个月", "accommodation": "包吃包住", "settlement": "按月结算",
                              "required_certificates": ["低压电工证"]},
    },
    {
        "title": "焊工", "company_name": "示例制造（演示）", "career_track": "blue_collar",
        "city": "佛山市", "salary_text": "300-400 元/天", "period": "day",
        "description": "岗位：焊工；地点：佛山；薪资：300-400 元/天。\n工期：长期。\n要求：焊工证，2 年以上经验。包住，按月结算。",
        "source_url": None,
        "blue_collar_terms": {"duration": "长期", "accommodation": "包住", "settlement": "按月结算",
                              "required_certificates": ["焊工证"]},
    },
    {
        "title": "叉车司机", "company_name": "示例物流（演示）", "career_track": "blue_collar",
        "city": "深圳市", "salary_text": "7000-9000 元/月", "period": "month",
        "description": "岗位：叉车司机；地点：深圳仓库；薪资：7000-9000 元/月。\n要求：叉车证，1 年以上经验。两班倒，包住。",
        "source_url": None,
        "blue_collar_terms": {"duration": "长期", "accommodation": "包住", "settlement": "按月结算",
                              "required_certificates": ["叉车证"]},
    },
    # 风险样本:用于验证风险信号(PRD 5.6:可验证规则)
    {
        "title": "高薪普工", "company_name": "示例风险（演示）", "career_track": "blue_collar",
        "city": "惠州市", "salary_text": "12000 元/月", "period": "month",
        "description": "岗位：普工；地点：惠州。\n待遇：12000 元/月，无需经验。入职需交服装费与押金，证件统一保管。",
        "source_url": None,
    },
]


def seed_demo_jobs() -> None:
    """写入演示岗位(幂等,按 dedupe 判断)。"""
    conn = database.get_conn()
    from ..services import job_service

    src = conn.execute("SELECT id FROM sources WHERE code='demo_seed'").fetchone()
    if not src:
        return
    source_id = src["id"]
    now = database.utcnow()
    for spec in DEMO_JOBS:
        salary = job_service.parse_salary_text(spec["salary_text"])
        dkey = job_service._dedupe_key(spec["company_name"], spec["title"], spec["city"], salary["period"])
        dup = conn.execute("SELECT 1 FROM jobs WHERE dedupe_key=? AND status='active'", (dkey,)).fetchone()
        if dup:
            continue
        loc = {"city": spec["city"]}
        conn.execute(
            "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method, title,"
            " company_name, career_track, location_json, salary_json, requirements_json, blue_collar_terms_json,"
            " description_text, first_seen_at, last_seen_at, last_verified_at, source_confidence, content_hash,"
            " dedupe_key, is_demo, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sanitizer.new_id(), None, source_id, None, spec["source_url"], "demo_seed",
                spec["title"], spec["company_name"], spec["career_track"],
                json.dumps(loc, ensure_ascii=False), json.dumps(salary, ensure_ascii=False), "{}",
                json.dumps(spec.get("blue_collar_terms"), ensure_ascii=False) if spec.get("blue_collar_terms") else None,
                spec["description"], now, now, now, 0.0,
                sanitizer.content_hash_text(spec["description"]), dkey, 1, "active", now, now,
            ),
        )
    conn.commit()


def seed_demo_user() -> str:
    """本地单用户模式:创建/返回默认用户(本地优先,无注册流程)。"""
    conn = database.get_conn()
    row = conn.execute("SELECT id FROM users WHERE display_name=? LIMIT 1", ("本地用户",)).fetchone()
    if row:
        return row["id"]
    uid = sanitizer.new_id()
    now = database.utcnow()
    conn.execute(
        "INSERT INTO users (id, email, display_name, locale, timezone, status, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (uid, None, "本地用户", "zh-CN", "Asia/Shanghai", "active", now, now),
    )
    conn.commit()
    return uid
