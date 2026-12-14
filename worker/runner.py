"""SQLite 持久化任务执行器(docs02 第 4 节)。

- 认领:BEGIN IMMEDIATE 短事务;事务外执行实际任务;
- 恢复:启动时把租约过期的任务恢复排队/标记失败;
- 授权类错误不无限重试。
"""
from __future__ import annotations

import asyncio
import json
import logging

from .. import config
from ..db import database
from ..security import sanitizer

log = logging.getLogger("jobpilot.worker")

# 错误码 -> 是否可重试(docs04 第 7 节)
NON_RETRYABLE_CODES = {
    "SOURCE_NOT_AUTHORIZED", "SOURCE_CAPABILITY_DISABLED", "POLICY_BLOCKED",
    "CONNECTOR_VERSION_UNSUPPORTED", "TASK_IDEMPOTENCY_CONFLICT",
}


def enqueue(task_type: str, payload: dict, *, priority: int = 5, delay_seconds: int = 0,
            max_attempts: int | None = None, idempotency_key: str | None = None) -> str:
    """入队。幂等键冲突时返回已有任务 ID(docs04:同一通知 dedupe 去重)。"""
    conn = database.get_conn()
    if idempotency_key:
        row = conn.execute("SELECT id FROM background_tasks WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if row:
            return row["id"]
    tid = sanitizer.new_id()
    now = database.utcnow()
    run_at = database.utcnow() if delay_seconds <= 0 else _now_plus(delay_seconds)
    with database.tx(immediate=True) as tx:
        if idempotency_key:
            row = tx.execute("SELECT id FROM background_tasks WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if row:
                return row["id"]
        tx.execute(
            "INSERT INTO background_tasks (id, task_type, payload_json, status, priority, run_at, attempts,"
            " max_attempts, idempotency_key, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (tid, task_type, json.dumps(payload, ensure_ascii=False), "queued", priority, run_at, 0,
             max_attempts or config.WORKER_MAX_ATTEMPTS_DEFAULT, idempotency_key, now, now),
        )
    return tid


def _now_plus(seconds: int) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def recover_leased_tasks() -> dict:
    """启动恢复(docs05 4.6:进程异常退出后,过期 lease 的任务恢复或失败)。"""
    now = database.utcnow()
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT id, attempts, max_attempts FROM background_tasks WHERE status='running' AND lease_until IS NOT NULL"
        " AND lease_until < ?",
        (now,),
    ).fetchall()
    recovered, failed = 0, 0
    with database.tx(immediate=True) as tx:
        for r in rows:
            if r["attempts"] >= r["max_attempts"]:
                tx.execute(
                    "UPDATE background_tasks SET status='failed', error_code='LEASE_EXPIRED', updated_at=? WHERE id=?",
                    (now, r["id"]),
                )
                failed += 1
            else:
                tx.execute(
                    "UPDATE background_tasks SET status='queued', locked_by=NULL, lease_until=NULL, updated_at=? WHERE id=?",
                    (now, r["id"]),
                )
                recovered += 1
    if recovered or failed:
        log.info("恢复 %d 个过期租约任务,失败 %d 个", recovered, failed)
    return {"recovered": recovered, "failed": failed}


def claim_task() -> dict | None:
    """认领一个到期任务(BEGIN IMMEDIATE 短事务;并发不重复认领)。"""
    now = database.utcnow()
    with database.tx(immediate=True) as tx:
        row = tx.execute(
            "SELECT * FROM background_tasks WHERE status='queued' AND run_at <= ?"
            " ORDER BY priority DESC, run_at ASC LIMIT 1",
            (now,),
        ).fetchone()
        if not row:
            return None
        tx.execute(
            "UPDATE background_tasks SET status='running', locked_by=?, lease_until=?, attempts=attempts+1,"
            " updated_at=? WHERE id=?",
            (f"worker-{sanitizer.new_trace_id()}", _now_plus(config.WORKER_LEASE_SECONDS), now, row["id"]),
        )
    return dict(row)


def _record_event(task_id: str, event_type: str, step: str | None, summary: str) -> None:
    conn = database.get_conn()
    conn.execute(
        "INSERT INTO task_events (id, task_id, event_type, step_name, result_summary, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (sanitizer.new_id(), task_id, event_type, step, sanitizer.sanitize_for_log(summary), database.utcnow()),
    )
    conn.commit()


def complete_task(task_id: str, ok: bool, summary: str, error_code: str | None = None,
                  retry_delay: int = 30) -> dict:
    """任务收尾:成功/失败/按策略重试。授权类错误不重试。"""
    now = database.utcnow()
    conn = database.get_conn()
    row = conn.execute("SELECT attempts, max_attempts FROM background_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return {"ok": False}
    _record_event(task_id, "completed" if ok else "failed", None, summary)
    with database.tx(immediate=True) as tx:
        if ok:
            tx.execute("UPDATE background_tasks SET status='succeeded', result_summary=?, error_code=NULL,"
                       " locked_by=NULL, lease_until=NULL, updated_at=? WHERE id=?",
                       (sanitizer.sanitize_for_log(summary, 500), now, task_id))
            return {"ok": True, "status": "succeeded"}
        non_retryable = error_code in NON_RETRYABLE_CODES
        exhausted = row["attempts"] >= row["max_attempts"]
        if non_retryable or exhausted:
            tx.execute(
                "UPDATE background_tasks SET status='failed', error_code=?, result_summary=?, locked_by=NULL,"
                " lease_until=NULL, updated_at=? WHERE id=?",
                (error_code or "TASK_FAILED", sanitizer.sanitize_for_log(summary, 500), now, task_id),
            )
            return {"ok": False, "status": "failed", "error_code": error_code}
        tx.execute(
            "UPDATE background_tasks SET status='queued', run_at=?, locked_by=NULL, lease_until=NULL,"
            " error_code=?, updated_at=? WHERE id=?",
            (_now_plus(retry_delay), error_code or "TASK_RETRY", now, task_id),
        )
        return {"ok": False, "status": "queued_for_retry", "error_code": error_code}


# ---------------- 任务处理器注册 ----------------
_HANDLERS: dict[str, object] = {}


def handler(task_type: str):
    def deco(fn):
        _HANDLERS[task_type] = fn
        return fn
    return deco


@handler("resume_parse")
def handle_resume_parse(payload: dict) -> tuple[bool, str, str | None]:
    from ..services import resume_service

    result = resume_service.parse_version(payload["version_id"])
    if result.get("ok"):
        return True, f"简历解析完成: {result['fields']} 个字段, 置信度 {result['confidence']}", None
    return False, f"简历解析失败: {result.get('error')}", "RESUME_PARSE_FAILED"


@handler("job_match")
def handle_job_match(payload: dict) -> tuple[bool, str, str | None]:
    from ..services import match_service

    results = match_service.match_profile_jobs(
        payload["career_profile_id"], payload["user_id"], payload.get("job_ids"))
    matched = sum(1 for r in results if r["hard_passed"])
    # 新岗位匹配完成 -> 站内通知(dedupe 按 画像+岗位)
    from ..services import progress_service
    for r in results:
        if r["hard_passed"] and r["score_display"] >= 60:
            progress_service.push_notification(
                payload["user_id"], "job.match",
                {"title": r["title"], "job_id": r["job_id"], "score": r["score_display"],
                 "missing": r["missing"], "notice": "匹配分是辅助筛选信号,不代表录用概率。"},
                dedupe_key=f"jobmatch:{payload['career_profile_id']}:{r['job_id']}")
    return True, f"匹配完成: {len(results)} 个岗位, {matched} 个符合硬条件", None


@handler("auto_analyze")
def handle_auto_analyze(payload: dict) -> tuple[bool, str, str | None]:
    """采集/导入后的完整分析链(画像→匹配→差距→市场→解读)。

    用户 2026-12-14 的明确要求:分析全部在后台自动进行,不再有「AI Agent」页。
    """
    from ..services import analysis_service

    return analysis_service.run(payload)


@handler("monitor_run")
def handle_monitor_run(payload: dict) -> tuple[bool, str, str | None]:
    """监测任务执行:只有授权允许的来源可自动访问(PRD 5.8)。
    P0 阶段所有来源均未获自动访问许可 -> 记录运行并提示手动导入,不伪装实时监测。"""
    from ..services import source_registry

    conn = database.get_conn()
    task_id = payload.get("monitor_task_id")
    row = conn.execute("SELECT * FROM monitor_tasks WHERE id=?", (task_id,)).fetchone()
    if not row or row["status"] != "active":
        return False, "监测任务不存在或已停用", "POLICY_BLOCKED"
    source_ids = json.loads(row["source_ids"])
    unauthorized = []
    for sid in source_ids:
        s = conn.execute("SELECT code, integration_status, capabilities FROM sources WHERE id=?", (sid,)).fetchone()
        if not s:
            continue
        caps = json.loads(s["capabilities"] or "{}")
        if s["integration_status"] not in ("approved_api", "approved_browser_assist") or not caps.get("auto_monitor"):
            unauthorized.append(s["code"])
    if unauthorized:
        return (False,
                f"来源 {unauthorized} 未获自动访问授权;任务暂停,请使用手动导入",
                "SOURCE_NOT_AUTHORIZED")
    # 授权来源的自动拉取在 P1 由连接器实现;P0 到此为止
    now = database.utcnow()
    with database.tx() as tx:
        tx.execute("UPDATE monitor_tasks SET last_run_at=?, next_run_at=?, updated_at=? WHERE id=?",
                   (now, _now_plus(24 * 3600), now, task_id))
    return True, f"监测运行完成(授权来源): {len(source_ids)} 个来源", None


class Worker:
    """FastAPI lifespan 内启动的 asyncio worker(docs02 4.3:单实例 --workers 1)。"""

    def __init__(self, poll_seconds: float | None = None):
        self.poll = poll_seconds or config.WORKER_POLL_SECONDS
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        recover_leased_tasks()
        self._task = asyncio.create_task(self._loop(), name="jobpilot-worker")
        log.info("任务 worker 已启动")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        database.close_conn()
        log.info("任务 worker 已停止")

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                claimed = await asyncio.to_thread(claim_task)
                if not claimed:
                    await asyncio.sleep(self.poll)
                    continue
                await self._execute(claimed)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("worker 循环异常: %s", e)
                await asyncio.sleep(self.poll)

    async def _execute(self, task: dict) -> None:
        task_id = task["id"]
        task_type = task["task_type"]
        payload = json.loads(task["payload_json"] or "{}")
        _record_event(task_id, "started", task_type, "")
        fn = _HANDLERS.get(task_type)
        if fn is None:
            complete_task(task_id, False, f"未知任务类型 {task_type}", "UNKNOWN_TASK_TYPE")
            return
        try:
            ok, summary, error_code = await asyncio.to_thread(fn, payload)
            complete_task(task_id, ok, summary, error_code)
        except Exception as e:
            complete_task(task_id, False, f"任务异常: {e}", "TASK_EXCEPTION")
