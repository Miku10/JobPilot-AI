"""数据源注册表:数据源目录、连接、授权状态(PRD 5.3 + docs03)。

- 连接成功必须有可审计的授权记录或可解释的手动导入状态;
- P0 不以平台 Cookie 是否有效作为连接成功标准;
- 无 Cookie/密码输入组件。
"""
from __future__ import annotations

import json

from ..db import database
from ..security import sanitizer

# 初始数据源目录(docs04 3.4;docs03 状态)
SEED_SOURCES = [
    {"code": "mohrss_public", "name": "中国公共招聘网", "source_type": "public_service",
     "official_url": "http://job.mohrss.gov.cn/", "integration_status": "manual_import_only",
     "capabilities": {"search": True, "auto_monitor": False, "manual_import": True, "manual_sync": True,
                      "note": "官方公开数据;手动触发同步,频率受限,仅限个人求职辅助"}},
    {"code": "greenhouse", "name": "Greenhouse 招聘板", "source_type": "enterprise",
     "official_url": "https://boards-api.greenhouse.io/", "integration_status": "manual_import_only",
     "capabilities": {"search": False, "auto_monitor": False, "manual_import": True, "manual_sync": True,
                      "note": "公司公开招聘板 JSON;手动按公司 token 同步,频率受限"}},
    {"code": "lever", "name": "Lever 招聘板", "source_type": "enterprise",
     "official_url": "https://api.lever.co/", "integration_status": "manual_import_only",
     "capabilities": {"search": False, "auto_monitor": False, "manual_import": True, "manual_sync": True,
                      "note": "公司公开招聘板 JSON;手动按公司 token 同步,频率受限"}},
    {"code": "ashby", "name": "Ashby 招聘板", "source_type": "enterprise",
     "official_url": "https://api.ashbyhq.com/", "integration_status": "manual_import_only",
     "capabilities": {"search": False, "auto_monitor": False, "manual_import": True, "manual_sync": True,
                      "note": "公司公开招聘板 JSON;手动按公司 token 同步,频率受限"}},
    {"code": "zhaopin", "name": "智联招聘", "source_type": "platform",
     "official_url": "https://www.zhaopin.com/", "integration_status": "not_configured",
     "capabilities": {"search": False, "auto_monitor": False, "manual_import": True,
                      "note": "待平台书面许可;暂不支持自动读取"}},
    {"code": "boss", "name": "BOSS直聘", "source_type": "platform",
     "official_url": "https://www.zhipin.com/", "integration_status": "not_configured",
     "capabilities": {"search": False, "auto_monitor": False, "manual_import": True,
                      "note": "平台协议限制自动化;未取得许可前不启用连接器"}},
    {"code": "yupao", "name": "鱼泡直聘", "source_type": "platform",
     "official_url": "https://www.yupao.com/", "integration_status": "not_configured",
     "capabilities": {"search": False, "auto_monitor": False, "manual_import": True,
                      "note": "蓝领来源;逐项向平台确认能力"}},
    {"code": "manual", "name": "手动导入", "source_type": "manual",
     "official_url": None, "integration_status": "manual_import_only",
     "capabilities": {"search": True, "auto_monitor": False, "manual_import": True,
                      "note": "用户主动导入;新导入即匹配"}},
]

CONNECTION_MODES = ("official_api", "local_browser", "manual")


def seed_sources() -> None:
    """初始化数据源目录(幂等)。"""
    conn = database.get_conn()
    now = database.utcnow()
    for s in SEED_SOURCES:
        row = conn.execute("SELECT id FROM sources WHERE code=?", (s["code"],)).fetchone()
        if row:
            continue
        conn.execute(
            "INSERT INTO sources (id, code, name, source_type, official_url, integration_status, policy_version,"
            " capabilities, last_reviewed_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (sanitizer.new_id(), s["code"], s["name"], s["source_type"], s["official_url"],
             s["integration_status"], "v1.2", json.dumps(s["capabilities"], ensure_ascii=False), now),
        )
    conn.commit()


def list_sources() -> list[dict]:
    rows = database.get_conn().execute("SELECT * FROM sources ORDER BY id").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["capabilities"] = json.loads(d["capabilities"] or "{}")
        out.append(d)
    return out


def get_source_by_code(code: str) -> dict | None:
    row = database.get_conn().execute("SELECT * FROM sources WHERE code=?", (code,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["capabilities"] = json.loads(d["capabilities"] or "{}")
    return d


def create_connection(user_id: str, payload: dict) -> dict:
    """建立连接;mode=manual 直接 active(可审计的手动导入状态);
    official_api/local_browser 在 P0 阶段一律 pending 并提示等待授权核验(PRD 7.4)。"""
    source = get_source_by_code(payload.get("source_code") or "")
    if not source:
        raise ValueError("数据源不存在")
    mode = payload.get("mode") or "manual"
    if mode not in CONNECTION_MODES:
        raise ValueError("非法连接模式")
    status = "active" if mode == "manual" else "pending"
    if mode != "manual" and source["integration_status"] in ("not_configured", "authorization_pending"):
        status = "pending"  # 等待授权核验;不伪装为在线连接
    cid = sanitizer.new_id()
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute(
            "INSERT INTO source_connections (id, user_id, source_id, mode, status, scopes, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (cid, user_id, source["id"], mode, status,
             json.dumps(payload.get("scopes") or [], ensure_ascii=False), now),
        )
    from ..security import audit
    audit.log_action(user_id, "source_connection.create", "source_connection", cid,
                     result=status, actor="user")
    return {"connection_id": cid, "source": source["name"], "mode": mode, "status": status}


def list_connections(user_id: str) -> list[dict]:
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT sc.*, s.name AS source_name, s.integration_status, s.capabilities FROM source_connections sc"
        " JOIN sources s ON s.id=sc.source_id WHERE sc.user_id=? ORDER BY sc.created_at DESC",
        (user_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["capabilities"] = json.loads(d["capabilities"] or "{}")
        out.append(d)
    return out


def revoke_connection(conn_id: str, user_id: str) -> dict:
    """撤销连接;相关任务及时停止(docs05 4.5)。"""
    conn = database.get_conn()
    row = conn.execute("SELECT id, source_id FROM source_connections WHERE id=? AND user_id=?",
                       (conn_id, user_id)).fetchone()
    if not row:
        raise ValueError("连接不存在")
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        tx.execute("UPDATE source_connections SET status='revoked', revoked_at=? WHERE id=?", (now, conn_id))
        tx.execute(
            "UPDATE monitor_tasks SET status='stopped', updated_at=? WHERE user_id=? AND status='active'"
            " AND source_ids LIKE ?",
            (now, user_id, f'%{row["source_id"]}%'),
        )
    from ..security import audit
    audit.log_action(user_id, "source_connection.revoke", "source_connection", conn_id, result="revoked", actor="user")
    return {"connection_id": conn_id, "status": "revoked"}
