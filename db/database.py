"""SQLite 连接层:PRAGMA、短事务、BEGIN IMMEDIATE 任务认领支持。

docs04 1.1:journal_mode=WAL、foreign_keys=ON、busy_timeout=5000、synchronous=FULL。
docs02 3.1:写事务尽量短;浏览器/模型/文件解析不得放在数据库事务内。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .. import config

_local = threading.local()
log = logging.getLogger("jobpilot.db")


def utcnow() -> str:
    """ISO 8601 UTC 时间字符串(docs04:时间统一 UTC 存储)。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _configure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    # autocommit 模式:无隐式事务;事务完全由 tx() 显式 BEGIN/COMMIT 控制(docs02 3.1 短事务)
    conn.isolation_level = None
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={config.SQLITE_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


def get_conn() -> sqlite3.Connection:
    """每线程一个连接(SQLite 连接不可跨线程共用)。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(str(config.DB_PATH), timeout=config.SQLITE_BUSY_TIMEOUT_MS / 1000)
        _configure(conn)
        _local.conn = conn
    return conn


def close_conn() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


@contextmanager
def tx(immediate: bool = False):
    """短事务上下文。immediate=True 用于任务认领(BEGIN IMMEDIATE)。"""
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def init_db() -> None:
    """建表与索引(docs04 第 3 节 + V1.3 增量)。幂等。"""
    config.ensure_dirs()
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT,
            display_name TEXT NOT NULL,
            locale TEXT NOT NULL DEFAULT 'zh-CN',
            timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled','deleting','deleted')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS career_profiles (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            profile_type TEXT NOT NULL CHECK (profile_type IN ('white_collar','blue_collar','hybrid')),
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            skills TEXT NOT NULL DEFAULT '[]',
            experience TEXT NOT NULL DEFAULT '[]',
            education TEXT NOT NULL DEFAULT '[]',
            certificates TEXT NOT NULL DEFAULT '[]',
            preferences TEXT NOT NULL DEFAULT '{}',
            constraints_json TEXT NOT NULL DEFAULT '{}',
            source_resume_ids TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_profiles_user ON career_profiles(user_id);

        CREATE TABLE IF NOT EXISTS resumes (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            profile_type TEXT NOT NULL DEFAULT 'white_collar',
            current_version_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_resumes_user ON resumes(user_id);

        CREATE TABLE IF NOT EXISTS resume_versions (
            id TEXT PRIMARY KEY,
            resume_id TEXT NOT NULL REFERENCES resumes(id) ON DELETE CASCADE,
            version_no INTEGER NOT NULL DEFAULT 1,
            file_relative_path TEXT,
            file_hash TEXT,
            file_size INTEGER,
            mime_type TEXT,
            parsed_json TEXT NOT NULL DEFAULT '{}',
            parse_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (parse_status IN ('pending','running','parsed','needs_review','failed')),
            confidence_summary REAL,
            user_confirmed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_resume_versions_resume ON resume_versions(resume_id);

        CREATE TABLE IF NOT EXISTS sources (
            id TEXT PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            source_type TEXT NOT NULL CHECK (source_type IN ('public_service','platform','enterprise','manual','demo')),
            official_url TEXT,
            integration_status TEXT NOT NULL DEFAULT 'manual_import_only'
                CHECK (integration_status IN ('not_configured','authorization_pending','approved_api','approved_browser_assist','manual_import_only','suspended_by_policy')),
            policy_version TEXT NOT NULL DEFAULT 'v1.2',
            capabilities TEXT NOT NULL DEFAULT '{}',
            last_reviewed_at TEXT
        );

        CREATE TABLE IF NOT EXISTS source_connections (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            mode TEXT NOT NULL CHECK (mode IN ('official_api','local_browser','manual')),
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','active','expired','revoked','error')),
            scopes TEXT NOT NULL DEFAULT '[]',
            last_sync_at TEXT,
            created_at TEXT NOT NULL,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_conn_user ON source_connections(user_id);

        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            source_id TEXT NOT NULL REFERENCES sources(id),
            source_record_id TEXT,
            source_url TEXT,
            source_method TEXT NOT NULL CHECK (source_method IN ('official_api','manual_import','approved_local_assist','demo_seed')),
            capture_channel TEXT CHECK (capture_channel IN ('paste','field_form','bookmarklet')),
            capture_host TEXT,
            title TEXT NOT NULL,
            company_name TEXT NOT NULL DEFAULT '',
            career_track TEXT NOT NULL DEFAULT 'unknown' CHECK (career_track IN ('white_collar','blue_collar','unknown')),
            category_code TEXT,
            location_json TEXT NOT NULL DEFAULT '{}',
            salary_json TEXT NOT NULL DEFAULT '{}',
            requirements_json TEXT NOT NULL DEFAULT '{}',
            blue_collar_terms_json TEXT,
            description_text TEXT NOT NULL DEFAULT '',
            employment_type TEXT NOT NULL DEFAULT 'full_time',
            work_mode TEXT NOT NULL DEFAULT 'onsite',
            published_at TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_verified_at TEXT,
            valid_until TEXT,
            source_confidence REAL NOT NULL DEFAULT 1.0,
            content_hash TEXT NOT NULL,
            dedupe_key TEXT,
            is_demo INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','expired','merged','removed')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source_id, source_record_id);
        CREATE INDEX IF NOT EXISTS idx_jobs_hash ON jobs(content_hash);
        CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs(dedupe_key);
        CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, career_track);
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_jobs_dedupe_active
            ON jobs(dedupe_key) WHERE status='active' AND dedupe_key IS NOT NULL;

        CREATE TABLE IF NOT EXISTS job_versions (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            version_no INTEGER NOT NULL,
            snapshot_json TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            change_summary TEXT,
            captured_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_job_versions_job ON job_versions(job_id);

        CREATE TABLE IF NOT EXISTS job_matches (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            career_profile_id TEXT NOT NULL REFERENCES career_profiles(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            score INTEGER NOT NULL,
            confidence REAL NOT NULL DEFAULT 0.0,
            hard_filter_results TEXT NOT NULL DEFAULT '[]',
            dimension_scores TEXT NOT NULL DEFAULT '{}',
            matched_evidence TEXT NOT NULL DEFAULT '[]',
            missing_requirements TEXT NOT NULL DEFAULT '[]',
            risk_signals TEXT NOT NULL DEFAULT '[]',
            model_version TEXT NOT NULL DEFAULT 'rules-1.0',
            ruleset_version TEXT NOT NULL DEFAULT 'v1.2',
            feedback TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_matches_user ON job_matches(user_id, career_profile_id, score);

        CREATE TABLE IF NOT EXISTS monitor_tasks (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            career_profile_id TEXT NOT NULL REFERENCES career_profiles(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            source_ids TEXT NOT NULL DEFAULT '[]',
            query_json TEXT NOT NULL DEFAULT '{}',
            schedule_type TEXT NOT NULL DEFAULT 'daily',
            schedule_expression TEXT NOT NULL DEFAULT '09:00',
            timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
            frequency_limit TEXT NOT NULL DEFAULT '{}',
            notification_policy TEXT NOT NULL DEFAULT '{"in_app":true}',
            budget_limit TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','stopped')),
            last_run_at TEXT,
            next_run_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_monitor_status ON monitor_tasks(status, next_run_at);

        CREATE TABLE IF NOT EXISTS background_tasks (
            id TEXT PRIMARY KEY,
            task_type TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','succeeded','partially_succeeded','failed','cancelled','waiting_approval','paused')),
            priority INTEGER NOT NULL DEFAULT 5,
            run_at TEXT NOT NULL,
            locked_by TEXT,
            lease_until TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            idempotency_key TEXT UNIQUE,
            result_summary TEXT,
            error_code TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_status ON background_tasks(status, run_at, priority);

        CREATE TABLE IF NOT EXISTS task_events (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            step_name TEXT,
            source_id TEXT,
            result_summary TEXT,
            trace_id TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id);

        CREATE TABLE IF NOT EXISTS agent_tasks (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            goal_text TEXT NOT NULL,
            plan_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','waiting_approval','succeeded','failed','cancelled')),
            policy_check_result TEXT,
            idempotency_key TEXT UNIQUE,
            started_at TEXT,
            finished_at TEXT,
            error_code TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            task_id TEXT,
            action_type TEXT NOT NULL,
            payload_preview TEXT NOT NULL DEFAULT '{}',
            risk_level TEXT NOT NULL DEFAULT 'L2' CHECK (risk_level IN ('L0','L1','L2','L3')),
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','expired')),
            requested_at TEXT NOT NULL,
            expires_at TEXT,
            decided_at TEXT,
            decision_reason TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_approvals_user ON approvals(user_id, status);

        CREATE TABLE IF NOT EXISTS applications (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            job_version_id TEXT,
            resume_version_id TEXT,
            status TEXT NOT NULL DEFAULT 'pending_review'
                CHECK (status IN ('pending_review','saved','preparing','applied','viewed','contacting','interview_scheduled','interview_done','offer','rejected','closed')),
            channel TEXT,
            applied_at TEXT,
            contact_name TEXT,
            next_action_at TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_applications_user ON applications(user_id, status);

        CREATE TABLE IF NOT EXISTS notifications (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            type TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            read_at TEXT,
            delivery_channel TEXT NOT NULL DEFAULT 'in_app',
            delivery_status TEXT NOT NULL DEFAULT 'pending',
            dedupe_key TEXT UNIQUE,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, read_at);

        CREATE TABLE IF NOT EXISTS audit_logs (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            actor TEXT NOT NULL DEFAULT 'system',
            action TEXT NOT NULL,
            resource_type TEXT,
            resource_id TEXT,
            authorization_id TEXT,
            result TEXT,
            trace_id TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_logs(user_id, created_at);

        CREATE TABLE IF NOT EXISTS consents (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            consent_type TEXT NOT NULL,
            purpose TEXT NOT NULL,
            notice_version TEXT NOT NULL DEFAULT 'v1.2',
            scope TEXT NOT NULL DEFAULT '{}',
            granted_at TEXT NOT NULL,
            withdrawn_at TEXT
        );

        CREATE TABLE IF NOT EXISTS saved_jobs (
            user_id TEXT NOT NULL,
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            saved_at TEXT NOT NULL,
            PRIMARY KEY (user_id, job_id)
        );
        """
    )
    from .schema_v13 import init_v13

    init_v13(conn)
    from ..services.ai_config_service import init_ai_config_table

    init_ai_config_table(conn)
    migrate_capture_columns(conn)
    migrate_growth_columns(conn)
    migrate_audit_detail(conn)
    migrate_hot_indexes(conn)
    conn.commit()


def migrate_growth_columns(conn) -> None:
    """成长任务补目标日期(用户:没有时间维度,"三个月补齐"无法落地)。

    用 table_xinfo 而不是 table_info:后者不返回生成列,本文件里已经踩过这个坑。
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_xinfo(growth_milestones)").fetchall()}
    if cols and "due_date" not in cols:
        conn.execute("ALTER TABLE growth_milestones ADD COLUMN due_date TEXT")


def migrate_audit_detail(conn) -> None:
    """审计表补 detail 列(此前 detail 被计算后丢弃,操作细节全部丢失)。"""
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(audit_logs)").fetchall()}
    if "detail" not in existing:
        conn.execute("ALTER TABLE audit_logs ADD COLUMN detail TEXT")


def migrate_hot_indexes(conn) -> None:
    """补齐热路径索引与岗位城市列。

    此前多个高频过滤/排序列完全没有索引:
    - 市场概览按 (persona_scope, observed_at) 过滤 → 全表扫
    - 匹配逐岗位查 (career_profile_id, job_id) → 无索引随机读
    - 岗位列表按 first_seen_at 排序 → 全表扫 + 排序
    - 城市筛选在 location_json 上做 LIKE → 整段 JSON 参与扫描
    """
    conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_market_obs_persona
            ON market_observations(persona_scope, observed_at);
        CREATE INDEX IF NOT EXISTS idx_matches_profile_job
            ON job_matches(career_profile_id, job_id);
        CREATE INDEX IF NOT EXISTS idx_jobs_active_seen
            ON jobs(first_seen_at DESC) WHERE status='active';
        CREATE INDEX IF NOT EXISTS idx_facts_user_type
            ON resume_facts(user_id, fact_type);
        CREATE INDEX IF NOT EXISTS idx_tasks_lease
            ON background_tasks(lease_until) WHERE status='running';
        CREATE INDEX IF NOT EXISTS idx_tasks_pending
            ON background_tasks(status, run_at) WHERE status IN ('queued','running');
    """)
    # 注意:PRAGMA table_info 不返回生成列,必须用 table_xinfo,
    # 否则每次启动都会重复 ALTER 并因 duplicate column 崩溃(VM 上实测踩过)。
    cols = {r[1] for r in conn.execute("PRAGMA table_xinfo(jobs)").fetchall()}
    if "capture_client" not in cols:
        # 采集客户端:extension=浏览器插件 / bookmarklet / paste / auto
        conn.execute("ALTER TABLE jobs ADD COLUMN capture_client TEXT")
    if "collect_method" not in cols:
        # 采集方式:cdp_api=用户开启采集会话时旁听页面自身接口所得
        conn.execute("ALTER TABLE jobs ADD COLUMN collect_method TEXT")
    if "city" not in cols:
        try:
            # 生成列:把城市从 JSON 里提出来,筛选不再扫描整段 location_json
            conn.execute("ALTER TABLE jobs ADD COLUMN city TEXT"
                         " GENERATED ALWAYS AS (json_extract(location_json, '$.city')) STORED")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e):
                raise
            log.warning("jobs.city 已存在,跳过生成列迁移: %s", e)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_city ON jobs(city, status)")


def migrate_capture_columns(conn) -> None:
    """为已存在的 jobs 表补充采集渠道列(ADD COLUMN 安全、幂等,不重建表)。

    capture_channel: paste=粘贴文本 / field_form=手动填写 / bookmarklet=浏览器书签采集
    capture_host:    采集来源站点主机名(如 www.zhipin.com)
    """
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "capture_channel" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN capture_channel TEXT"
                     " CHECK (capture_channel IN ('paste','field_form','bookmarklet'))")
    if "capture_host" not in existing:
        conn.execute("ALTER TABLE jobs ADD COLUMN capture_host TEXT")
    # 历史数据回填:仅手动导入行标记为粘贴渠道;官方同步行保持 NULL(不是用户采集)
    conn.execute("UPDATE jobs SET capture_channel='paste'"
                 " WHERE capture_channel IS NULL AND source_method='manual_import'")


def self_check() -> dict:
    """启动自检(docs05 4.6):WAL、外键、busy_timeout、数据目录可写。"""
    conn = get_conn()
    results = {
        "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
        "foreign_keys": conn.execute("PRAGMA foreign_keys").fetchone()[0],
        "busy_timeout_ms": conn.execute("PRAGMA busy_timeout").fetchone()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "data_dir_writable": os.access(config.DATA_DIR, os.W_OK),
        "fts5": bool(conn.execute("SELECT count(*) FROM pragma_module_list WHERE name='fts5'").fetchone()[0]),
    }
    ok = (
        results["journal_mode"] == "wal"
        and results["foreign_keys"] == 1
        and results["data_dir_writable"]
    )
    results["ok"] = ok
    return results
