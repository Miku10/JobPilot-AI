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


def ensure_dirs() -> None:
    """启动自检前确保目录存在。"""
    for d in (DATA_DIR, FILES_DIR, FILES_RESUMES, FILES_CERTIFICATES, FILES_EXPORTS, LOGS_DIR, BACKUPS_DIR):
        d.mkdir(parents=True, exist_ok=True)
