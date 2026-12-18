"""市场洞察服务(V1.3 MI-001~009)。

- 从岗位库生成可追溯的市场观察记录(授权依据、观察时间、指纹);
- 按窗口聚合 mention_rate / employer_coverage / period_change;
- 低样本保护:样本不足只给 observation,不给强趋势结论;
- 同一岗位(dedupe/content_hash)不重复计数(docs08 MI-T05)。
"""
from __future__ import annotations

import json
from collections import defaultdict

from ..db import database
from ..security import sanitizer

CALC_VERSION = "v1.3.0"
MIN_JOBS_FOR_TREND = 10       # 低于此样本数 -> insufficient_sample
MIN_SOURCES_FOR_TREND = 2     # 单一来源 -> observation


def sync_observations_from_jobs(user_id: str | None = None) -> dict:
    """把岗位库(公开来源 + 用户导入)同步为市场观察记录。幂等:按 job_id 已存在跳过。"""
    conn = database.get_conn()
    now = database.utcnow()
    rows = conn.execute(
        "SELECT j.*, s.code AS source_code, s.source_type AS src_type FROM jobs j"
        " JOIN sources s ON s.id=j.source_id WHERE j.status='active'"
    ).fetchall()
    auth_by_code = {
        "demo_seed": "内置演示数据(虚构,仅用于界面演示)",
        "manual": "用户主动导入(user_attested_source)",
        "mohrss_public": "待书面确认;当前仅演示统计口径",
        "zhaopin": "未授权;当前仅演示统计口径",
        "boss": "未授权;当前仅演示统计口径",
        "yupao": "未授权;当前仅演示统计口径",
    }
    src_type_by_code = {"demo_seed": "demo", "manual": "user_import", "mohrss_public": "public_service",
                        "zhaopin": "platform", "boss": "platform", "yupao": "platform"}
    created = 0
    with database.tx(immediate=True) as tx:
        for j in rows:
            dup = tx.execute("SELECT 1 FROM market_observations WHERE job_id=?", (j["id"],)).fetchone()
            if dup:
                continue
            loc = json.loads(j["location_json"] or "{}")
            salary = json.loads(j["salary_json"] or "{}")
            role_code = (j["category_code"] or j["title"] or "unknown").lower()[:60]
            window = f"{(j['first_seen_at'] or now)[:10]}:{now[:10]}"
            tx.execute(
                "INSERT INTO market_observations (id, user_id, source_id, source_type, role_code, role_name,"
                " persona_scope, region_code, industry_code, published_at, observed_at, sample_window, raw_ref,"
                " authorization_basis, content_fingerprint, job_id, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sanitizer.new_id(), j["user_id"], j["source_id"], src_type_by_code.get(j["source_code"], "unknown"),
                 role_code, j["title"], j["career_track"] if j["career_track"] != "unknown" else "white_collar",
                 loc.get("city"), None, j["published_at"], now, window,
                 (j["description_text"] or "")[:500], auth_by_code.get(j["source_code"], "未记录"),
                 j["content_hash"], j["id"], now),
            )
            created += 1
    return {"observations_created": created, "jobs_seen": len(rows)}


def _window_bounds(window_days: int) -> tuple[str, str, str]:
    from datetime import datetime, timedelta, timezone
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=window_days)
    prev_start = start - timedelta(days=window_days)
    # 与 utcnow() 相同格式(毫秒+Z),保证 ISO 字符串比较语义一致
    fmt = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return fmt(start), fmt(end), fmt(prev_start)


def market_overview(user_id: str, persona: str = "white_collar", region: str | None = None,
                    window_days: int = 30) -> dict:
    """市场概览(MI-002):岗位数、去重企业数、地区分布、薪资区间。全部带样本口径。"""
    conn = database.get_conn()
    sync_observations_from_jobs(user_id)
    start, end, prev_start = _window_bounds(window_days)
    where = ["persona_scope=?", "observed_at>=?", "observed_at<=?"]
    params: list = [persona, start, end]
    if region:
        where.append("region_code LIKE ?")
        params.append(f"%{region}%")
    rows = conn.execute(
        f"SELECT * FROM market_observations WHERE {' AND '.join(where)}", params
    ).fetchall()

    job_fingerprints = set()
    employers = set()
    region_dist: dict[str, int] = defaultdict(int)
    source_dist: dict[str, int] = defaultdict(int)
    salary_mins = []
    for r in rows:
        job_fingerprints.add(r["content_fingerprint"] or r["id"])
        source_dist[r["source_type"]] += 1
        if r["region_code"]:
            region_dist[r["region_code"]] += 1
    # 去重企业:从岗位表取 company_name(指纹对齐)
    for fp in job_fingerprints:
        jr = conn.execute(
            "SELECT company_name, salary_json FROM jobs WHERE content_hash=? LIMIT 1", (fp,)
        ).fetchone()
        if jr:
            if jr["company_name"]:
                employers.add(jr["company_name"])
            sal = json.loads(jr["salary_json"] or "{}")
            if sal.get("min"):
                salary_mins.append((sal["min"], sal.get("period")))
    n_jobs = len(job_fingerprints)
    unique_sources = len(source_dist)
    insufficient = n_jobs < MIN_JOBS_FOR_TREND or unique_sources < MIN_SOURCES_FOR_TREND
    return {
        "persona": persona,
        "window_days": window_days,
        "window": {"start": start, "end": end},
        "sample": {
            "job_count": n_jobs,
            "unique_employers": len(employers),
            "unique_sources": unique_sources,
            "source_distribution": dict(source_dist),
            "region_distribution": dict(sorted(region_dist.items(), key=lambda kv: -kv[1])[:8]),
        },
        "salary": {
            "min_observed": min(salary_mins)[0] if salary_mins else None,
            "max_observed": max(salary_mins)[0] if salary_mins else None,
            "periods": sorted({p for _, p in salary_mins}) if salary_mins else [],
            "note": "不同计薪周期未做换算合并",
        },
        "signal_level": "observation" if insufficient else "trend_candidate",
        "limitations": [x for x in [
            "样本来自本地岗位库(公开来源 + 用户导入),不代表市场全量",
            "当前可用来源较少,统计口径以本地可见数据为准" if unique_sources <= 2 else "",
            "样本不足时不提供强趋势结论" if insufficient else "",
        ] if x],
        "data_cutoff": end,
    }


def _fitted_corpus(user_id: str) -> str:
    """和我对得上的岗位(job_matches score>=60)的正文,用来剔除无关技能。"""
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT j.description_text d FROM job_matches m JOIN jobs j ON j.id = m.job_id"
        " WHERE m.user_id=? AND m.score >= 60 ORDER BY m.score DESC LIMIT 40", (user_id,)).fetchall()
    return "\n".join(str(r["d"] or "").lower() for r in rows)


def skill_trends(user_id: str, persona: str = "white_collar", region: str | None = None,
                 window_days: int = 30, limit: int = 15, relevant: bool = False) -> dict:
    """技能需求趋势(MI-004/007/008):mention_rate、employer_coverage、period_change + 证据。"""
    conn = database.get_conn()
    sync_observations_from_jobs(user_id)
    start, end, prev_start = _window_bounds(window_days)
    where = ["persona_scope=?", "observed_at>=?", "observed_at<=?"]
    params: list = [persona, start, end]
    if region:
        where.append("region_code LIKE ?")
        params.append(f"%{region}%")
    rows = conn.execute(
        f"SELECT * FROM market_observations WHERE {' AND '.join(where)}", params
    ).fetchall()
    prev_rows = conn.execute(
        f"SELECT * FROM market_observations WHERE persona_scope=? AND observed_at>=? AND observed_at<?",
        [persona, prev_start, start],
    ).fetchall()

    def window_stats(obs_rows):
        total_jobs = len({r["content_fingerprint"] or r["id"] for r in obs_rows})
        employers_total = set()
        skill_hits: dict[str, dict] = defaultdict(lambda: {"jobs": set(), "employers": set(), "sources": set()})
        for r in obs_rows:
            jr = conn.execute("SELECT company_name FROM jobs WHERE content_hash=? LIMIT 1",
                              (r["content_fingerprint"] or "",)).fetchone()
            employer = jr["company_name"] if jr and jr["company_name"] else r["id"]
            employers_total.add(employer)
            text = (r["raw_ref"] or "") + " " + r["role_name"]
            for skill in conn.execute("SELECT id, canonical_name, aliases_json FROM skill_taxonomy WHERE is_active=1 AND (persona_scope=? OR persona_scope='both')", (persona,)).fetchall():
                names = [skill["canonical_name"]] + json.loads(skill["aliases_json"] or "[]")
                if any(n.lower() in text.lower() for n in names):
                    h = skill_hits[skill["id"]]
                    h["jobs"].add(r["content_fingerprint"] or r["id"])
                    h["employers"].add(employer)
                    h["sources"].add(r["source_type"])
        return total_jobs, len(employers_total), skill_hits

    total_jobs, total_employers, hits = window_stats(rows)
    prev_total, _, prev_hits = window_stats(prev_rows) if prev_rows else (0, 0, {})

    out = []
    for skill_id, h in hits.items():
        skill = conn.execute("SELECT canonical_name, category FROM skill_taxonomy WHERE id=?", (skill_id,)).fetchone()
        mention_rate = len(h["jobs"]) / total_jobs if total_jobs else 0.0
        prev_rate = None
        if prev_total:
            ph = prev_hits.get(skill_id)
            prev_rate = len(ph["jobs"]) / prev_total if ph else 0.0
        n_sources = len(h["sources"])
        insufficient = total_jobs < MIN_JOBS_FOR_TREND or n_sources < MIN_SOURCES_FOR_TREND
        if insufficient:
            signal = "insufficient_sample" if total_jobs < MIN_JOBS_FOR_TREND else "observation"
            confidence = "low"
        elif prev_rate is None:
            signal, confidence = "observation", "low"
        else:
            delta = mention_rate - prev_rate
            if delta > 0.05:
                signal, confidence = "rising", "medium"
            elif delta < -0.05:
                signal, confidence = "falling", "medium"
            else:
                signal, confidence = "stable", "medium"
        out.append({
            "skill_id": skill_id,
            "skill_name": skill["canonical_name"] if skill else skill_id,
            "category": skill["category"] if skill else None,
            "mention_count": len(h["jobs"]),
            "job_count": total_jobs,
            "mention_rate": round(mention_rate, 3),
            "mention_rate_display": f"{len(h['jobs'])}/{total_jobs}",
            "employer_count": len(h["employers"]),
            "employer_coverage": f"{len(h['employers'])}/{total_employers}",
            "source_count": n_sources,
            "previous_mention_rate": round(prev_rate, 3) if prev_rate is not None else None,
            "period_change": round(mention_rate - prev_rate, 3) if prev_rate is not None else None,
            "trend_signal": signal,
            "confidence": confidence,
            "window": {"start": start, "end": end, "days": window_days},
            "calculation_version": CALC_VERSION,
        })
    out.sort(key=lambda x: -x["mention_rate"])
    out = out[:limit]
    # 只算"和你能对上的岗位"里真正出现的技能:市场样本混着设计/产品岗,
    # 不筛就会把「交互设计」推给运维(用户明确说这没用)。
    if relevant:
        corpus = _fitted_corpus(user_id)
        if corpus:
            out = [x for x in out if str(x.get("skill_name") or "").lower() in corpus]
    # 保存快照(可追溯)。同一 (persona, region, window) 只保留最新一批:
    # 此前每次分析都追加一行,同一技能堆到 12 行,聚合时会重复计算。
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "DELETE FROM role_skill_demand WHERE role_code=? AND persona_scope=?"
            " AND IFNULL(region_code,'')=IFNULL(?,'') AND window_start=? AND window_end=?",
            (f"persona:{persona}", persona, region, start, end))
        for item in out:
            tx.execute(
                "INSERT OR REPLACE INTO role_skill_demand (id, role_code, skill_id, region_code, persona_scope,"
                " window_start, window_end, mention_count, job_count, employer_count, source_count, mention_rate,"
                " previous_mention_rate, trend_signal, confidence, calculation_version, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sanitizer.new_id(), f"persona:{persona}", item["skill_id"], region, persona,
                 start, end, item["mention_count"], item["job_count"], item["employer_count"],
                 item["source_count"], item["mention_rate"], item["previous_mention_rate"],
                 item["trend_signal"], item["confidence"], CALC_VERSION, now),
            )
    return {"persona": persona, "region": region, "window_days": window_days,
            "sample": {"job_count": total_jobs, "employer_count": total_employers},
            "skills": out,
            "limitations": ["技术热度不等于招聘需求;样本不足时不给出强趋势结论",
                            "mention_rate = 提及岗位数/有效岗位样本数(分子分母同时展示)"]}


def trend_detail(trend_id: str) -> dict | None:
    """单条趋势证据详情(MI-007):口径、样本、来源、局限。"""
    conn = database.get_conn()
    r = conn.execute("SELECT * FROM role_skill_demand WHERE id=?", (trend_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    skill = conn.execute("SELECT canonical_name, category, aliases_json FROM skill_taxonomy WHERE id=?",
                         (d["skill_id"],)).fetchone()
    d["skill"] = dict(skill) if skill else None
    d["methodology"] = {
        "formula": "mention_rate = 提及该技能的岗位数 / 有效岗位样本数;employer_coverage = 去重企业数/有效企业样本数",
        "min_jobs_for_trend": MIN_JOBS_FOR_TREND,
        "min_sources_for_trend": MIN_SOURCES_FOR_TREND,
        "calculation_version": d["calculation_version"],
        "limitations": ["本地样本非市场全量;来源构成见市场概览;样本为零或来源中断时不得判为需求下降"],
    }
    return d
