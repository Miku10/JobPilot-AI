"""通知与求职进度服务。

PRD 5.8/5.9:
- 通知含来源、发现时间、匹配理由、新鲜度;dedupe_key 用户级去重;
- 投递状态由用户确认;不得把"点击原平台链接"误记为"已投递"。
"""
from __future__ import annotations

import logging

import json

from ..db import database
from ..security import sanitizer

log = logging.getLogger("jobpilot.notify")

APP_STATUSES = (
    "pending_review", "saved", "preparing", "applied", "viewed", "contacting",
    "interview_scheduled", "interview_done", "offer", "rejected", "closed",
)


# SSE 广播等外部监听器由 main 在启动时注册,避免服务层反向依赖应用入口。
_listeners = []


def register_listener(fn) -> None:
    """注册 (user_id, event) 回调。"""
    if fn not in _listeners:
        _listeners.append(fn)


def _emit(user_id: str, event: dict) -> None:
    for fn in list(_listeners):
        try:
            fn(user_id, event)
        except Exception as e:  # 广播失败不能影响业务写入,但必须留痕
            log.warning("通知广播失败(不影响已写入的通知): %s", e)


def push_notification(user_id: str, ntype: str, payload: dict, dedupe_key: str | None = None) -> str | None:
    """站内通知;dedupe_key 冲突时跳过(用户级去重,docs05 第 6 节)。"""
    nid = sanitizer.new_id()
    conn = database.get_conn()
    try:
        with database.tx(immediate=True) as tx:
            if dedupe_key:
                dup = tx.execute("SELECT 1 FROM notifications WHERE dedupe_key=?", (dedupe_key,)).fetchone()
                if dup:
                    return None
            tx.execute(
                "INSERT INTO notifications (id, user_id, type, payload_json, delivery_channel, delivery_status,"
                " dedupe_key, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (nid, user_id, ntype, json.dumps(payload, ensure_ascii=False), "in_app", "sent",
                 dedupe_key, database.utcnow()),
            )
        _emit(user_id, {"type": ntype, "id": nid, "payload": payload})
        return nid
    except Exception as e:
        # 此前静默 return None:通知写失败完全不可见。至少留下可诊断记录。
        log.warning("站内通知写入失败: type=%s err=%s", ntype, e)
        return None


def list_notifications(user_id: str, unread_only: bool = False) -> list[dict]:
    conn = database.get_conn()
    sql = "SELECT * FROM notifications WHERE user_id=?"
    if unread_only:
        sql += " AND read_at IS NULL"
    rows = conn.execute(sql + " ORDER BY created_at DESC LIMIT 100", (user_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        out.append(d)
    return out


def mark_read(user_id: str, notification_id: str | None = None) -> dict:
    now = database.utcnow()
    with database.tx() as tx:
        if notification_id:
            tx.execute("UPDATE notifications SET read_at=? WHERE id=? AND user_id=? AND read_at IS NULL",
                       (now, notification_id, user_id))
        else:
            tx.execute("UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL", (now, user_id))
    return {"ok": True}


def create_application(user_id: str, payload: dict) -> dict:
    """新建投递记录;必须关联岗位(PRD 8.6:记录关联岗位版本与简历版本)。"""
    job_id = payload.get("job_id")
    if not job_id:
        raise ValueError("必须提供 job_id")
    conn = database.get_conn()
    job = conn.execute("SELECT id FROM jobs WHERE id=? AND status='active'", (job_id,)).fetchone()
    if not job:
        raise ValueError("岗位不存在或已失效")
    status = payload.get("status") or "pending_review"
    if status not in APP_STATUSES:
        raise ValueError("非法投递状态")
    if status == "applied" and not payload.get("user_attested_applied"):
        # 系统不得自动把状态记为已投递(PRD 5.9)
        raise ValueError("标记'已投递'需要用户确认(user_attested_applied)")
    aid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx() as tx:
        tx.execute(
            "INSERT INTO applications (id, user_id, job_id, job_version_id, resume_version_id, status, channel,"
            " applied_at, contact_name, next_action_at, notes, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, user_id, job_id, payload.get("job_version_id"), payload.get("resume_version_id"), status,
             payload.get("channel"), now if status == "applied" else payload.get("applied_at"),
             payload.get("contact_name"), payload.get("next_action_at"), payload.get("notes"), now, now),
        )
    return get_application(aid, user_id)


def update_application(app_id: str, user_id: str, payload: dict) -> dict:
    existing = get_application(app_id, user_id)
    if not existing:
        raise ValueError("投递记录不存在")
    fields = {}
    if payload.get("status"):
        status = payload["status"]
        if status not in APP_STATUSES:
            raise ValueError("非法投递状态")
        if status == "applied" and existing["status"] != "applied":
            if not payload.get("user_attested_applied"):
                raise ValueError("标记'已投递'需要用户确认(user_attested_applied)")
        fields["status"] = status
    for k in ("resume_version_id", "channel", "contact_name", "next_action_at", "notes"):
        if k in payload:
            fields[k] = payload[k]
    if fields.get("status") == "applied":
        fields["applied_at"] = database.utcnow()
    sets = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [database.utcnow(), app_id, user_id]
    with database.tx() as tx:
        tx.execute(f"UPDATE applications SET {sets}, updated_at=? WHERE id=? AND user_id=?", vals)
    return get_application(app_id, user_id)


def get_application(app_id: str, user_id: str) -> dict | None:
    row = database.get_conn().execute(
        "SELECT * FROM applications WHERE id=? AND user_id=?", (app_id, user_id)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    job = database.get_conn().execute(
        "SELECT title, company_name, source_url, career_track FROM jobs WHERE id=?", (d["job_id"],)
    ).fetchone()
    d["job"] = dict(job) if job else None
    return d


def list_applications(user_id: str, status: str | None = None) -> list[dict]:
    conn = database.get_conn()
    sql = ("SELECT a.*, j.title AS job_title, j.company_name, j.career_track FROM applications a"
           " JOIN jobs j ON j.id=a.job_id WHERE a.user_id=?")
    params: list = [user_id]
    if status:
        sql += " AND a.status=?"
        params.append(status)
    rows = conn.execute(sql + " ORDER BY a.updated_at DESC", params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["job"] = {"title": d.pop("job_title"), "company_name": d.pop("company_name"),
                    "career_track": d.pop("career_track")}
        out.append(d)
    return out
