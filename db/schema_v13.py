"""V1.3 增量表结构(docs07:技能词典/市场观察/竞争力/成长计划/简历事实)。

沿用 V1.2 存储约定;主键沿用 TEXT UUID;市场快照按窗口聚合。
"""
from __future__ import annotations

V13_SCHEMA = """
CREATE TABLE IF NOT EXISTS skill_taxonomy (
    id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    category TEXT NOT NULL,
    persona_scope TEXT NOT NULL DEFAULT 'both' CHECK (persona_scope IN ('white_collar','blue_collar','both')),
    aliases_json TEXT NOT NULL DEFAULT '[]',
    taxonomy_version TEXT NOT NULL DEFAULT 'v1.3',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE(canonical_name, category, taxonomy_version)
);

CREATE TABLE IF NOT EXISTS market_observations (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    source_id TEXT REFERENCES sources(id),
    source_type TEXT NOT NULL,
    role_code TEXT,
    role_name TEXT NOT NULL,
    persona_scope TEXT NOT NULL,
    region_code TEXT,
    industry_code TEXT,
    published_at TEXT,
    observed_at TEXT NOT NULL,
    sample_window TEXT,
    raw_ref TEXT,
    authorization_basis TEXT NOT NULL,
    retention_until TEXT,
    content_fingerprint TEXT,
    job_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_obs_role ON market_observations(role_code, region_code, observed_at);
CREATE INDEX IF NOT EXISTS idx_market_obs_job ON market_observations(job_id);

CREATE TABLE IF NOT EXISTS role_skill_demand (
    id TEXT PRIMARY KEY,
    role_code TEXT NOT NULL,
    skill_id TEXT NOT NULL REFERENCES skill_taxonomy(id),
    region_code TEXT,
    persona_scope TEXT NOT NULL DEFAULT 'white_collar',
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    mention_count INTEGER NOT NULL DEFAULT 0,
    job_count INTEGER NOT NULL DEFAULT 0,
    employer_count INTEGER NOT NULL DEFAULT 0,
    source_count INTEGER NOT NULL DEFAULT 0,
    mention_rate REAL,
    previous_mention_rate REAL,
    trend_signal TEXT NOT NULL DEFAULT 'insufficient_sample'
        CHECK (trend_signal IN ('rising','falling','stable','observation','insufficient_sample')),
    confidence TEXT NOT NULL DEFAULT 'low' CHECK (confidence IN ('high','medium','low')),
    calculation_version TEXT NOT NULL DEFAULT 'v1.3.0',
    created_at TEXT NOT NULL,
    UNIQUE(role_code, skill_id, region_code, window_start, window_end, calculation_version)
);
CREATE INDEX IF NOT EXISTS idx_demand_role_window ON role_skill_demand(role_code, region_code, window_start);
CREATE INDEX IF NOT EXISTS idx_demand_skill ON role_skill_demand(skill_id, window_start);

CREATE TABLE IF NOT EXISTS candidate_skills (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    skill_id TEXT NOT NULL REFERENCES skill_taxonomy(id),
    self_level INTEGER CHECK (self_level BETWEEN 1 AND 5),
    status TEXT NOT NULL DEFAULT 'user_claimed'
        CHECK (status IN ('confirmed_with_evidence','user_claimed','pending_verification','learning','transferable')),
    last_used_at TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, skill_id)
);

CREATE TABLE IF NOT EXISTS skill_evidence (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    skill_id TEXT REFERENCES skill_taxonomy(id),
    evidence_type TEXT NOT NULL CHECK (evidence_type IN ('work','project','file','certificate','user_statement')),
    title TEXT NOT NULL,
    description TEXT,
    file_ref TEXT,
    related_project_id TEXT,
    verification_status TEXT NOT NULL DEFAULT 'pending' CHECK (verification_status IN ('verified','pending','rejected')),
    user_confirmed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_user_skill ON skill_evidence(user_id, skill_id, verification_status);

CREATE TABLE IF NOT EXISTS career_gap_analyses (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    target_role_id TEXT,
    target_role_name TEXT NOT NULL,
    persona_scope TEXT NOT NULL DEFAULT 'white_collar',
    market_window_start TEXT,
    market_window_end TEXT,
    result_json TEXT NOT NULL,
    explanation TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'low',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gap_user ON career_gap_analyses(user_id, created_at);

CREATE TABLE IF NOT EXISTS growth_plans (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    target_role_name TEXT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS growth_milestones (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES growth_plans(id) ON DELETE CASCADE,
    skill_id TEXT REFERENCES skill_taxonomy(id),
    gap_analysis_id TEXT,
    title TEXT NOT NULL,
    rationale TEXT,
    deliverable TEXT NOT NULL,
    acceptance_criteria TEXT,
    estimated_effort TEXT,
    status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo','doing','blocked','done','archived')),
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_milestones_plan ON growth_milestones(plan_id, status);

CREATE TABLE IF NOT EXISTS resume_facts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    fact_type TEXT NOT NULL CHECK (fact_type IN ('work','project','responsibility','achievement','skill_use','certificate','portfolio','user_note')),
    content TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('resume_parsed','user_input','growth_deliverable','certificate_file')),
    source_ref TEXT,
    evidence_status TEXT NOT NULL DEFAULT 'pending_verification'
        CHECK (evidence_status IN ('material_confirmed','user_claimed','pending_verification','rejected')),
    user_confirmed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_user ON resume_facts(user_id, evidence_status);

CREATE TABLE IF NOT EXISTS resume_fact_links (
    id TEXT PRIMARY KEY,
    fact_id TEXT NOT NULL REFERENCES resume_facts(id) ON DELETE CASCADE,
    draft_version_id TEXT NOT NULL,
    target_role_name TEXT,
    selected INTEGER NOT NULL DEFAULT 0,
    display_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE(fact_id, draft_version_id)
);

CREATE TABLE IF NOT EXISTS resume_draft_versions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    target_role_name TEXT NOT NULL,
    target_job_id TEXT,
    base_resume_version_id TEXT,
    draft_content TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','reviewed','exported')),
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_drafts_user ON resume_draft_versions(user_id, created_at);

CREATE TABLE IF NOT EXISTS resume_draft_claims (
    id TEXT PRIMARY KEY,
    draft_version_id TEXT NOT NULL REFERENCES resume_draft_versions(id) ON DELETE CASCADE,
    claim_text TEXT NOT NULL,
    fact_ids_json TEXT NOT NULL DEFAULT '[]',
    source_status TEXT NOT NULL DEFAULT 'user_claimed',
    review_status TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending','approved','rejected'))
);

CREATE TABLE IF NOT EXISTS learning_resources (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    provider TEXT,
    resource_type TEXT NOT NULL DEFAULT 'course',
    url TEXT,
    skill_id TEXT REFERENCES skill_taxonomy(id),
    cost_note TEXT,
    freshness_checked_at TEXT,
    created_at TEXT NOT NULL
);

-- 自动分析链的运行记录:采集/导入之后后台自动跑完整条分析,
-- 用户不需要逐个点按钮。界面只读这张表来展示"正在分析/已完成/用的哪条引擎"。
CREATE TABLE IF NOT EXISTS analysis_runs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','partial','failed')),
    engine TEXT NOT NULL DEFAULT 'rule' CHECK (engine IN ('rule','ai','mixed')),
    steps_json TEXT NOT NULL DEFAULT '[]',
    summary_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analysis_runs_user ON analysis_runs(user_id, created_at);

-- 每条结论的人话解读。engine 字段是硬约束:规则算出来的绝不标成 AI。
CREATE TABLE IF NOT EXISTS analysis_insights (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT,
    text TEXT NOT NULL,
    engine TEXT NOT NULL CHECK (engine IN ('rule','ai')),
    model TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analysis_insights_run ON analysis_insights(run_id);
-- 主简历:用户亲手维护的那一份(编辑为主,不是事实清单)。
-- 岗位变体由它派生,派生结果存在 resume_draft_versions 里。
CREATE TABLE IF NOT EXISTS resume_master (
    user_id TEXT PRIMARY KEY,
    content TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'from_resume',
    updated_at TEXT NOT NULL
);
"""


def init_v13(conn) -> None:
    """V1.3 增量建表(幂等,随 init_db 调用)。"""
    conn.executescript(V13_SCHEMA)
