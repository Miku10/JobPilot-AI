"""画像服务:职业画像 CRUD(PRD 5.1)。"""
from __future__ import annotations

import json

from ..db import database
from ..security import sanitizer

PROFILE_TYPES = ("white_collar", "blue_collar", "hybrid")


def create_profile(user_id: str, payload: dict) -> dict:
    ptype = payload.get("profile_type")
    if ptype not in PROFILE_TYPES:
        raise ValueError("profile_type 必须是 white_collar/blue_collar/hybrid")
    title = (payload.get("title") or "").strip()
    if not title:
        raise ValueError("画像名称必填")
    pid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx() as tx:
        tx.execute(
            "INSERT INTO career_profiles (id, user_id, profile_type, title, summary, skills, experience, education,"
            " certificates, preferences, constraints_json, source_resume_ids, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid, user_id, ptype, title, payload.get("summary") or "",
                json.dumps(payload.get("skills") or [], ensure_ascii=False),
                json.dumps(payload.get("experience") or [], ensure_ascii=False),
                json.dumps(payload.get("education") or [], ensure_ascii=False),
                json.dumps(payload.get("certificates") or [], ensure_ascii=False),
                json.dumps(payload.get("preferences") or {}, ensure_ascii=False),
                json.dumps(payload.get("constraints") or {}, ensure_ascii=False),
                json.dumps(payload.get("source_resume_ids") or [], ensure_ascii=False),
                now, now,
            ),
        )
    return get_profile(pid, user_id)


def update_profile(profile_id: str, user_id: str, payload: dict) -> dict:
    existing = get_profile(profile_id, user_id)
    if not existing:
        raise ValueError("画像不存在")
    fields = {}
    if payload.get("title"):
        fields["title"] = payload["title"].strip()
    if "summary" in payload:
        fields["summary"] = payload["summary"] or ""
    for k in ("skills", "experience", "education", "certificates", "preferences", "constraints", "source_resume_ids"):
        if k in payload:
            fields[k] = json.dumps(payload[k], ensure_ascii=False)
    if payload.get("profile_type") in PROFILE_TYPES:
        fields["profile_type"] = payload["profile_type"]
    if not fields:
        return existing
    sets = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [database.utcnow(), profile_id]
    with database.tx() as tx:
        # 目标隔离:只更新本人的画像(验收:修改一个目标不得覆盖其他目标)
        tx.execute(f"UPDATE career_profiles SET {sets}, updated_at=? WHERE id=? AND user_id=?", vals + [user_id])
    return get_profile(profile_id, user_id)


def get_profile(profile_id: str, user_id: str) -> dict | None:
    row = database.get_conn().execute(
        "SELECT * FROM career_profiles WHERE id=? AND user_id=?", (profile_id, user_id)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    for k in ("skills", "experience", "education", "certificates", "source_resume_ids"):
        d[k] = json.loads(d[k] or "[]")
    d["preferences"] = json.loads(d["preferences"] or "{}")
    d["constraints"] = json.loads(d.pop("constraints_json") or "{}")
    return d


def list_profiles(user_id: str) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT * FROM career_profiles WHERE user_id=? ORDER BY created_at", (user_id,)
    ).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        for k in ("skills", "experience", "education", "certificates", "source_resume_ids"):
            d[k] = json.loads(d[k] or "[]")
        d["preferences"] = json.loads(d["preferences"] or "{}")
        d["constraints"] = json.loads(d.pop("constraints_json") or "{}")
        out.append(d)
    return out


def delete_profile(profile_id: str, user_id: str) -> dict:
    with database.tx() as tx:
        cur = tx.execute("DELETE FROM career_profiles WHERE id=? AND user_id=?", (profile_id, user_id))
        if cur.rowcount == 0:
            raise ValueError("画像不存在")
    return {"deleted": profile_id}
