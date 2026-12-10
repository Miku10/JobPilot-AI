"""应用配置:路径、数据库、服务绑定。

V1.2 约束(README/docs02):本地优先、单实例、SQLite WAL、附件本地私有目录。
"""
from __future__ import annotations

import os
from pathlib import Path

# 项目根目录(jobpilot 包的上一级)
BASE_DIR = Path(__file__).resolve().parent.parent

# 数据目录:默认 BASE_DIR/data,可用 JOBPILOT_DATA_DIR 覆盖
DATA_DIR = Path(os.environ.get("JOBPILOT_DATA_DIR", BASE_DIR / "data")).resolve()
DB_PATH = DATA_DIR / "jobpilot.db"
FILES_DIR = DATA_DIR / "files"
FILES_RESUMES = FILES_DIR / "resumes"
FILES_CERTIFICATES = FILES_DIR / "certificates"
FILES_EXPORTS = FILES_DIR / "exports"
LOGS_DIR = DATA_DIR / "logs"
BACKUPS_DIR = DATA_DIR / "backups"

# Web 服务绑定(安全:默认只绑回环地址)
HOST = os.environ.get("JOBPILOT_HOST", "127.0.0.1")
PORT = int(os.environ.get("JOBPILOT_PORT", "8000"))

# 单实例约束(docs02 第 4.3 节:Uvicorn 固定 --workers 1)
WORKERS = 1

# 上传限制(docs02 第 9 节:限制大小/扩展名/MIME)
MAX_UPLOAD_MB = 20
ALLOWED_RESUME_EXTENSIONS = {".pdf", ".docx", ".txt"}
ALLOWED_RESUME_MIMES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
}

# Worker 参数(docs02 第 4.2 节)
WORKER_POLL_SECONDS = 2
WORKER_LEASE_SECONDS = 120
WORKER_MAX_ATTEMPTS_DEFAULT = 3

# SQLite 核心参数(docs04 第 1.1 节)
SQLITE_BUSY_TIMEOUT_MS = 5000

# 演示数据标识(PRD 8.3/验收 4.1:演示数据必须标记 DEMO)
DEMO_SOURCE_LABEL = "demo_seed"

# 书签采集令牌:防止任意网页向本地服务写入数据(仅本机可读,不上传)
CAPTURE_TOKEN_PATH = DATA_DIR / "capture_token"
# 单次采集的正文上限(字符):只取当前页可见文本,不做整站抓取
CAPTURE_MAX_CHARS = 20000


def _read_or_create_token(path) -> str:
    """读取或生成受限令牌文件(首次生成随机值,权限尽量收紧)。"""
    ensure_dirs()
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    import secrets
    token = secrets.token_urlsafe(24)
    path.write_text(token, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


def get_or_create_capture_token() -> str:
    """书签采集令牌:防止任意网页向本地服务写入数据。"""
    return _read_or_create_token(CAPTURE_TOKEN_PATH)


# 访问令牌:此前所有 API 无任何鉴权,服务绑到 0.0.0.0 后,
# 同一局域网内任意设备都能读取全部简历/画像、改 AI 配置、操控浏览器,
# 甚至 confirm=DELETE 清空数据库。默认只放行回环地址,其余必须过令牌门。
ACCESS_TOKEN_PATH = DATA_DIR / "access_token"
SESSION_COOKIE = "jp_session"


def get_or_create_access_token() -> str:
    return _read_or_create_token(ACCESS_TOKEN_PATH)


def ensure_dirs() -> None:
    """启动自检前确保目录存在。"""
    for d in (DATA_DIR, FILES_DIR, FILES_RESUMES, FILES_CERTIFICATES, FILES_EXPORTS, LOGS_DIR, BACKUPS_DIR):
        d.mkdir(parents=True, exist_ok=True)
