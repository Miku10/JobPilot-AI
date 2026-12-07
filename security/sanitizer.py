"""安全工具:ID 生成、哈希、脱敏、SSRF 防护、上传校验。

docs05 4.7 / docs03 第 6 节:
- 日志与审计不落 Cookie/密码/完整授权头;
- 恶意 URL(私网/metadata)拦截;
- 上传限制大小、扩展名、MIME。
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
import uuid
from pathlib import Path

from .. import config

PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+)")
ID_CARD_RE = re.compile(r"(?<!\d)(\d{6})\d{8}(\w)(?!\d)")


def new_id() -> str:
    return str(uuid.uuid4())


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def sha256_hex(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def content_hash_text(text: str) -> str:
    return sha256_hex(text.encode("utf-8"))


def mask_sensitive(text: str) -> str:
    """手机号/邮箱/身份证号默认遮蔽(PRD 5.2)。"""
    if not text:
        return text
    text = PHONE_RE.sub(lambda m: m.group(1)[:3] + "****" + m.group(1)[7:], text)
    text = EMAIL_RE.sub(lambda m: m.group(1)[:2] + "***@" + m.group(2), text)
    text = ID_CARD_RE.sub(lambda m: m.group(1) + "********" + m.group(2), text)
    return text


def sanitize_for_log(text: str, limit: int = 200) -> str:
    """日志/审计/事件摘要脱敏并截断。禁止出现 Cookie/密码/完整授权头。"""
    if not text:
        return ""
    cleaned = mask_sensitive(text)
    lowered = cleaned.lower()
    for kw in ("cookie", "password", "authorization", "token", "session"):
        lowered_clean = cleaned.lower()
        start = lowered_clean.find(kw)
        while start != -1:
            line_end = cleaned.find("\n", start)
            if line_end == -1:
                line_end = len(cleaned)
            cleaned = cleaned[:start] + "[REDACTED]" + cleaned[line_end:]
            lowered_clean = cleaned.lower()
            start = lowered_clean.find(kw, start + len("[REDACTED]"))
    return cleaned[:limit]


_BLOCKED_HOST_SUFFIXES = (
    ".internal",
    ".local",
    "localhost",
)


def validate_source_url(url: str) -> str:
    """SSRF 拦截(docs05 测试矩阵:私网/metadata URL 拒绝)。返回规范化 URL。"""
    import posixpath
    from urllib.parse import urlparse

    if not url:
        return url
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL 必须是 http/https")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("URL 缺少主机名")
    if any(host == s or host.endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        raise ValueError("不允许访问内网/本机地址")
    try:
        ip = ipaddress.ip_address(host)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError("不允许访问私网/保留地址")
        if str(ip) in ("169.254.169.254", "100.100.100.200"):
            raise ValueError("不允许访问 metadata 地址")
    except ValueError as e:
        if "不允许" in str(e):
            raise
        # 域名解析失败按普通域名处理(不做 DNS 解析,避免 SSRF 探测)
    return url.strip()


def safe_filename(name: str) -> str:
    keep = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", Path(name).name)
    return keep[:80] or "file"


def validate_resume_upload(filename: str, mime: str | None, size: int) -> str:
    """返回规范化的扩展名;不合法则抛 ValueError(docs02 第 9 节)。"""
    ext = Path(filename).suffix.lower()
    if ext not in config.ALLOWED_RESUME_EXTENSIONS:
        raise ValueError(f"不支持的文件类型 {ext};仅允许 PDF/DOCX/TXT")
    if mime and mime not in config.ALLOWED_RESUME_MIMES:
        raise ValueError(f"不支持的 MIME 类型 {mime}")
    if size <= 0:
        raise ValueError("空文件")
    if size > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f"文件超过 {config.MAX_UPLOAD_MB}MB 限制")
    return ext
