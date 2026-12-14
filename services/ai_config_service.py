"""AI 模型配置服务:API 地址/Key/模型名 本地存储;LLM 客户端工厂。

- 配置存 SQLite(ai_config 表),API Key 以本机密钥混淆存储(不上传、不进日志/审计);
- LLM 仅接收完成当前任务的最小字段(合规约束);
- 兼容 OpenAI 兼容接口(/chat/completions),便于接入各类模型服务。
"""
from __future__ import annotations

import base64
import logging
from urllib.parse import urlparse
import json
import os

import httpx

from ..db import database
from ..security import audit, sanitizer

_MACHINE_KEY = None


def _machine_key() -> bytes:
    """本机混淆密钥(非高安全存储;正式部署应使用系统凭证库)。"""
    global _MACHINE_KEY
    if _MACHINE_KEY is None:
        raw = os.environ.get("JOBPILOT_SECRET", "jobpilot-local-secret-v1")
        _MACHINE_KEY = raw.encode("utf-8")[:32].ljust(32, b"0")
    return _MACHINE_KEY


def _keystream(n: int) -> bytes:
    """把 32 字节机器密钥延展到 n 字节。

    实测缺陷:此前用 zip(data, _machine_key()),zip 在短的一侧就停,
    于是**超过 32 字符的 API Key 会被截断存库**,读出来是 32 字符的假 Key,
    平台返回 401「无效的令牌」(curl 同一 Key 却正常 —— 用户实测到的现象)。
    """
    k = _machine_key()
    return (k * (n // len(k) + 1))[:n]


def _mask_store(key_plain: str) -> str:
    data = key_plain.encode("utf-8")
    enc = bytes(b ^ k for b, k in zip(data, _keystream(len(data))))
    return base64.b64encode(enc).decode("ascii")


def _mask_load(stored: str | None) -> str | None:
    if not stored:
        return None
    try:
        enc = base64.b64decode(stored)
        return bytes(b ^ k for b, k in zip(enc, _keystream(len(enc)))).decode("utf-8")
    except Exception:
        return None


def init_ai_config_table(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            provider TEXT NOT NULL DEFAULT 'openai_compatible',
            base_url TEXT NOT NULL DEFAULT '',
            api_key_stored TEXT,
            model TEXT NOT NULL DEFAULT '',
            temperature REAL NOT NULL DEFAULT 0.3,
            enabled INTEGER NOT NULL DEFAULT 0,
            last_test_at TEXT,
            last_test_ok INTEGER,
            updated_at TEXT NOT NULL
        );
        """
    )


def get_config(mask_key: bool = True) -> dict:
    conn = database.get_conn()
    row = conn.execute("SELECT * FROM ai_config WHERE id=1").fetchone()
    if not row:
        return {"provider": "openai_compatible", "base_url": "", "model": "",
                "temperature": 0.3, "enabled": False, "has_api_key": False}
    d = dict(row)
    has_key = bool(d.get("api_key_stored"))
    out = {
        "provider": d["provider"],
        "base_url": d["base_url"],
        "model": d["model"],
        "temperature": d["temperature"],
        "enabled": bool(d["enabled"]),
        "has_api_key": has_key,
        "last_test_at": d.get("last_test_at"),
        "last_test_ok": bool(d["last_test_ok"]) if d.get("last_test_ok") is not None else None,
    }
    if not mask_key and has_key:
        out["api_key"] = _mask_load(d["api_key_stored"])
    return out


def save_config(user_id: str, payload: dict) -> dict:
    base_url = (payload.get("base_url") or "").strip().rstrip("/")
    model = (payload.get("model") or "").strip()
    if base_url and not base_url.startswith(("http://", "https://")):
        raise ValueError("API 地址必须以 http(s):// 开头")
    if base_url:
        # 本机推理服务(ollama / lmstudio 等)是合法用法,但会被通用 SSRF 规则拦下,
        # 因此这里显式放开"仅回环"这一类,其余仍走 SSRF 校验,并强制 https 以免密钥明文上网。
        host = urlparse(base_url).hostname or ""
        is_loopback = host in ("127.0.0.1", "localhost", "::1") or host.startswith("127.")
        if is_loopback:
            if urlparse(base_url).scheme != "http":
                raise ValueError("本机地址请使用 http://")
        else:
            if urlparse(base_url).scheme != "https":
                raise ValueError("远程 API 地址必须使用 https,避免密钥明文传输")
            base_url = sanitizer.validate_source_url(base_url + "/models")[:-len("/models")]
    enabled = bool(payload.get("enabled"))
    if enabled and (not base_url or not model):
        raise ValueError("启用 AI 前必须填写 API 地址与模型名")
    conn = database.get_conn()
    now = database.utcnow()
    existing = conn.execute("SELECT api_key_stored, base_url FROM ai_config WHERE id=1").fetchone()
    key_stored = existing["api_key_stored"] if existing else None
    old_base = (existing["base_url"] if existing else "") or ""
    new_key = payload.get("api_key")
    if base_url and base_url != old_base:
        # 端点变更 → 旧密钥立即作废,必须重新输入。
        # 否则只需改 base_url 再点一次"测试",服务端就会把真实 Key 以 Bearer 发往新域名。
        if new_key:
            key_stored = _mask_store(new_key.strip())
        else:
            key_stored = None
            if payload.get("require_key", True):
                raise ValueError("更换 API 地址后必须重新填写密钥(防止既有密钥被发往新地址)")
    elif new_key:  # 地址未变且提供了新 Key 才覆盖
        key_stored = _mask_store(new_key.strip())
    if enabled and not key_stored and payload.get("require_key", True):
        pass  # 部分本地服务(如 ollama)无需 Key
    with database.tx(immediate=True) as tx:
        if existing:
            tx.execute(
                "UPDATE ai_config SET provider=?, base_url=?, api_key_stored=?, model=?, temperature=?,"
                " enabled=?, updated_at=? WHERE id=1",
                (payload.get("provider") or "openai_compatible", base_url, key_stored, model,
                 float(payload.get("temperature") or 0.3), 1 if enabled else 0, now),
            )
        else:
            tx.execute(
                "INSERT INTO ai_config (id, provider, base_url, api_key_stored, model, temperature, enabled,"
                " updated_at) VALUES (1,?,?,?,?,?,?,?)",
                (payload.get("provider") or "openai_compatible", base_url, key_stored, model,
                 float(payload.get("temperature") or 0.3), 1 if enabled else 0, now),
            )
    audit.log_action(user_id, "ai.config.save", "ai_config", "1",
                     detail=f"enabled={enabled} model={model}", actor="user")
    return get_config()


async def test_connection(user_id: str) -> dict:
    """测试连通性:发送 1 token 的最小请求。"""
    cfg = get_config(mask_key=False)
    if not cfg.get("base_url") or not cfg.get("model"):
        raise ValueError("请先填写 API 地址与模型名")
    headers = {}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "temperature": 0,
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(f"{cfg['base_url']}/chat/completions",
                                  headers=headers, json=body)
            ok = r.status_code == 200
            detail = "连接成功" if ok else f"HTTP {r.status_code}: {r.text[:150]}"
    except Exception as e:
        ok, detail = False, str(e)[:200]
    conn = database.get_conn()
    conn.execute("UPDATE ai_config SET last_test_at=?, last_test_ok=? WHERE id=1",
                 (database.utcnow(), 1 if ok else 0))
    conn.commit()
    audit.log_action(user_id, "ai.config.test", "ai_config", "1",
                     result="ok" if ok else "failed", actor="user")
    return {"ok": ok, "detail": detail}


async def chat(messages: list[dict], max_tokens: int = 800, temperature: float | None = None) -> str | None:
    """内部 LLM 调用入口(合规:仅传最小必要字段;未启用返回 None,调用方回退规则引擎)。"""
    cfg = get_config(mask_key=False)
    if not cfg.get("enabled") or not cfg.get("base_url") or not cfg.get("model"):
        return None
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {
        "model": cfg["model"],
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature if temperature is not None else cfg.get("temperature", 0.3),
    }
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(f"{cfg['base_url']}/chat/completions",
                                  headers=headers, json=body)
            r.raise_for_status()
            data = r.json()
            return data["choices"][0]["message"]["content"]
    except Exception as e:
        # 此前写成 `from ..security import sanitize_for_log`,但 security/__init__.py 是空的,
        # 于是在异常处理里再抛 ImportError —— 调用方拿不到 None 回退,AI 失败会连坐整条链路。
        from ..security.sanitizer import sanitize_for_log

        log = logging.getLogger("jobpilot.ai")
        log.warning("AI 调用失败,回退规则结果: %s", sanitize_for_log(str(e), 150))
        return None
