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


def _normalize_numeric_host(host: str) -> str | None:
    """把各种数字写法还原成标准 IP 字面量。

    覆盖浏览器/库实际会接受的写法:十进制整数、十六进制、点分各段的八进制/
    十六进制与前导零、以及 127.1 / 10.1 这类短写形式。
    返回 None 表示不是数字型主机名。
    """
    def _part(seg: str) -> int | None:
        s = seg.strip().lower()
        if not s:
            return None
        try:
            if s.startswith("0x"):
                return int(s, 16)
            if len(s) > 1 and s.startswith("0") and s[1:].isdigit():
                return int(s, 8)          # 八进制(0177 = 127)
            return int(s, 10)
        except ValueError:
            return None

    if host.isdigit():                    # 2130706433
        n = int(host)
        if n > 0xFFFFFFFF:
            return None
        return ".".join(str((n >> (8 * (3 - i))) & 0xFF) for i in range(4))
    if host.startswith("0x") and host[2:].isalnum():
        try:
            n = int(host, 16)
        except ValueError:
            return None
        if 0 <= n <= 0xFFFFFFFF:
            return ".".join(str((n >> (8 * (3 - i))) & 0xFF) for i in range(4))
        return None
    if "." in host or (host and all(c in "0123456789abcdefxX." for c in host)):
        segs = host.split(".")
        if all(re.fullmatch(r"0[xX]?[0-9a-fA-F]+", s or "x") for s in segs) and segs[0] != "x":
            vals = []
            for s in segs:
                v = _part(s)
                if v is None or v > 0xFFFFFFFF:
                    return None
                vals.append(v)
            # 段数不足 4 时按 inet_aton 规则把最后一段展开到剩余字节
            if len(vals) == 1:
                n = vals[0]
            elif len(vals) == 2:
                n = (vals[0] << 24) | vals[1]
            elif len(vals) == 3:
                n = (vals[0] << 24) | (vals[1] << 16) | vals[2]
            else:
                n = (vals[0] << 24) | (vals[1] << 16) | (vals[2] << 8) | vals[3]
            return ".".join(str((n >> (8 * (3 - i))) & 0xFF) for i in range(4))
    return None


def _ip_is_forbidden(ip) -> bool:
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified
            or (getattr(ip, "ipv4_mapped", None) is not None and _ip_is_forbidden(ip.ipv4_mapped)))


_METADATA_HOSTS = {
    "metadata.google.internal", "metadata.goog",
    "instance-data", "169.254.169.254", "metadata",
}


def validate_source_url(url: str) -> str:
    """SSRF 拦截(docs05 测试矩阵:私网/metadata URL 拒绝)。返回规范化 URL。

    加固点(此前可被绕过):
    1. 数字型主机名(十进制/十六进制/八进制/短写)先还原为标准 IP 再判定;
    2. 域名做 DNS 解析并校验**全部** A/AAAA 记录,阻断 rebinding 到内网;
    3. 解析失败按拒绝处理(取不到地址的 URL 本身也无法抓取)。
    """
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
    if host in _METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        raise ValueError("不允许访问 metadata 地址")

    # 1) 数字写法还原
    literal = _normalize_numeric_host(host)
    if literal is not None:
        host = literal
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass                     # 不是 IP 字面量,走下面的 DNS 校验
    else:
        if _ip_is_forbidden(ip):
            raise ValueError("不允许访问私网/保留地址")
        return url.strip()

    # 2) 域名:解析并校验所有记录
    import socket

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError("无法解析该主机名,已拒绝访问")
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _ip_is_forbidden(ip):
            raise ValueError("该域名解析到私网/保留地址,已拒绝访问")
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
