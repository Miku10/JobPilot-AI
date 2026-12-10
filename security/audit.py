"""审计:所有 Agent 写操作和外部动作可审计(docs04 设计原则 6)。

两条落点:
1. `audit_logs` 表 —— 供应用内查询与筛选;
2. `data/audit/audit-YYYYMM.jsonl` **追加式文件台账** —— 即使有人执行"删除全部数据"
   (该操作会清空 audit_logs 表),外部动作的证据链依然存在,可事后追溯。
detail 一律脱敏后入库/入文件,禁止记录原始凭证。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from .. import config
from ..db import database
from .sanitizer import new_id, new_trace_id, sanitize_for_log

log = logging.getLogger("jobpilot.audit")

_DETAIL_MAX = 500


def _append_journal(record: dict) -> None:
    """追加式台账:按月子文件;失败只告警,绝不影响业务主流程。"""
    try:
        stamp = record.get("ts") or database.utcnow()
        d = config.DATA_DIR / "audit"
        d.mkdir(parents=True, exist_ok=True)
        fp = d / f"audit-{stamp[:7]}.jsonl"
        with open(fp, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        # 台账是"额外"证据链,写失败不能把业务请求打成 500
        log.warning("审计台账写入失败(不影响主流程): %s", e)


def log_action(
    user_id: str | None,
    action: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    result: str | None = None,
    actor: str = "system",
    trace_id: str | None = None,
    detail: str | None = None,
) -> None:
    """写审计日志;detail 会脱敏截断,禁止记录原始凭证。"""
    safe_detail = None
    if detail is not None:
        # 此前 detail 被"脱敏后丢弃",导致所有操作细节全部丢失、事后无法追溯。
        safe_detail = str(sanitize_for_log(str(detail)))[:_DETAIL_MAX]
    created = database.utcnow()
    tid = trace_id or new_trace_id()
    conn = database.get_conn()
    try:
        conn.execute(
            "INSERT INTO audit_logs (id, user_id, actor, action, resource_type, resource_id,"
            " result, trace_id, detail, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                new_id(),
                user_id,
                actor,
                action,
                resource_type,
                resource_id,
                result,
                tid,
                safe_detail,
                created,
            ),
        )
    except Exception as e:
        # 老库尚未加 detail 列时降级写入,审计不能反过来把业务请求打成 500
        log.warning("审计写入(detail 版)失败,降级重试: %s", e)
        conn.execute(
            "INSERT INTO audit_logs (id, user_id, actor, action, resource_type, resource_id,"
            " result, trace_id, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (new_id(), user_id, actor, action, resource_type, resource_id, result, tid, created),
        )
    _append_journal({
        "ts": created, "user_id": user_id, "actor": actor, "action": action,
        "resource_type": resource_type, "resource_id": resource_id,
        "result": result, "trace_id": tid, "detail": safe_detail,
    })


def recent(user_id: str | None = None, limit: int = 50) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT id, user_id, actor, action, resource_type, resource_id, result,"
        " trace_id, detail, created_at FROM audit_logs"
        + (" WHERE user_id=? " if user_id else "")
        + "ORDER BY created_at DESC LIMIT ?",
        (user_id, limit) if user_id else (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def journal_files() -> list[Path]:
    d = config.DATA_DIR / "audit"
    return sorted(d.glob("audit-*.jsonl")) if d.exists() else []
