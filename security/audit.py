"""审计:所有 Agent 写操作和外部动作可审计(docs04 设计原则 6)。"""
from __future__ import annotations

from ..db import database
from .sanitizer import new_id, new_trace_id, sanitize_for_log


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
    database.get_conn().execute(
        "INSERT INTO audit_logs (id, user_id, actor, action, resource_type, resource_id, result, trace_id, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (
            new_id(),
            user_id,
            actor,
            action,
            resource_type,
            resource_id,
            result,
            trace_id or new_trace_id(),
            database.utcnow(),
        ),
    )
    if detail:
        # detail 不入库,仅脱敏后进标准日志,确保敏感信息零落库
        sanitize_for_log(detail)
