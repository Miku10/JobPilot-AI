"""简历服务:上传、解析(PDF/DOCX/TXT)、置信度、人工确认。

PRD 5.2:
- 字段保留证据来源(文件名、段落)与置信度;
- 低置信度字段进入 needs_review;
- 手机号/邮箱/证件默认遮蔽展示。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import config
from ..db import database
from ..security import sanitizer

SKILL_VOCAB = [
    "Python", "Java", "Go", "C++", "JavaScript", "TypeScript", "SQL", "FastAPI", "Django",
    "Flask", "React", "Vue", "Spring", "Linux", "Docker", "Kubernetes", "Git", "SQLite",
    "MySQL", "PostgreSQL", "Redis", "Kafka", "TensorFlow", "PyTorch", "机器学习", "深度学习",
    "产品设计", "项目管理", "数据分析", "用户研究", "Agent", "LLM", "大模型", "产品规划",
    "CAD", "电工", "焊工", "木工", "瓦工", "铲车", "叉车", "起重", "配电", "维修",
    "低压电工证", "高压电工证", "焊工证", "叉车证", "高处作业证",
]

EDU_PATTERNS = [
    (re.compile(r"(博士|硕士研究生|硕士|本科|大专|中专|高中)"), 0.9),
    (re.compile(r"(985|211|双一流)"), 0.7),
]

CERT_PATTERNS = re.compile(r"(低压电工证|高压电工证|焊工证|叉车证|高处作业证|职业资格证书|普通话证书|驾驶证|教师资格证)")


def _extract_text(file_path: Path, ext: str) -> str:
    if ext == ".txt":
        return file_path.read_text(encoding="utf-8", errors="replace")
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        pages = []
        for i, page in enumerate(reader.pages):
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                pages.append("")
        return "\n".join(pages)
    if ext == ".docx":
        import docx

        document = docx.Document(str(file_path))
        parts = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells if c.text.strip()))
        return "\n".join(parts)
    raise ValueError(f"不支持的扩展名 {ext}")


def _confidence(evidence: str | None) -> float:
    if not evidence:
        return 0.3
    return 0.9 if len(evidence) > 4 else 0.6


def parse_resume_text(text: str) -> dict:
    """启发式结构化解析;每个字段带 value/confidence/evidence/review_status。"""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    fields: dict[str, dict] = {}

    def put(key: str, value, evidence: str | None, conf: float | None = None):
        if value in (None, "", [], {}):
            return
        c = conf if conf is not None else _confidence(evidence)
        fields[key] = {
            "value": value,
            "confidence": round(c, 2),
            "evidence_ref": (evidence or "")[:120],
            "review_status": "confirmed" if c >= 0.85 else "needs_review",
        }

    # 姓名:第一行短中文(不含联系方式)
    if lines:
        first = lines[0]
        if 2 <= len(first) <= 12 and not sanitizer.PHONE_RE.search(first) and "@" not in first:
            put("name", first, f"第1行: {first}", 0.55)

    m = sanitizer.PHONE_RE.search(text)
    if m:
        put("phone", m.group(1), "正则匹配手机号", 0.95)
    m = sanitizer.EMAIL_RE.search(text)
    if m:
        put("email", m.group(0), "正则匹配邮箱", 0.95)

    for pat, conf in EDU_PATTERNS:
        m = pat.search(text)
        if m:
            put("education", m.group(1), f"关键词: {m.group(1)}", conf)
            break

    skills = sorted({s for s in SKILL_VOCAB if re.search(re.escape(s), text, re.IGNORECASE)})
    put("skills", skills, "技能词表匹配", 0.8 if skills else None)

    certs = sorted(set(CERT_PATTERNS.findall(text)))
    put("certificates", certs, "证书词表匹配", 0.85 if certs else None)

    # 工作经历:按"公司/任职/项目"关键词行
    exp_lines = [
        l for l in lines
        if re.search(r"(公司|科技|有限|集团|事业部|项目部|工程队|任职|工作于)", l) and len(l) < 60
    ][:8]
    if exp_lines:
        put("experience", exp_lines, "经历关键词行", 0.5)

    # 期望:城市/薪资
    m = re.search(r"(期望(?:城市|地点)[:：]?\s*([\u4e00-\u9fa5]{2,8}))", text)
    if m:
        put("expected_city", m.group(2), m.group(1), 0.7)
    m = re.search(r"(期望薪资[:：]?\s*([\d.]+\s*[Kk万千]?-?[\d.]*\s*[Kk万千]?[元]?\s*[/每]?\s*[日天月年]?))", text)
    if m:
        put("expected_salary", m.group(2).strip(), m.group(1), 0.7)

    low = [k for k, v in fields.items() if v["review_status"] == "needs_review"]
    status = "needs_review" if low or not fields else "parsed"
    return {"fields": fields, "needs_review_keys": low, "parse_status": status}


def create_resume(user_id: str, name: str, profile_type: str, ext: str, data: bytes) -> dict:
    """写入本地私有目录并创建版本记录;返回 resume 与 version。"""
    config.ensure_dirs()
    resume_id = sanitizer.new_id()
    version_id = sanitizer.new_id()
    rel_dir = f"{user_id}/{resume_id}"
    abs_dir = config.FILES_RESUMES / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{version_id}{ext}"
    (abs_dir / fname).write_bytes(data)
    rel_path = f"resumes/{rel_dir}/{fname}"
    now = database.utcnow()
    conn = database.get_conn()
    with database.tx() as tx:
        tx.execute(
            "INSERT INTO resumes (id, user_id, name, profile_type, current_version_id, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (resume_id, user_id, sanitizer.safe_filename(name), profile_type, version_id, now, now),
        )
        tx.execute(
            "INSERT INTO resume_versions (id, resume_id, version_no, file_relative_path, file_hash, file_size,"
            " mime_type, parsed_json, parse_status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                version_id, resume_id, 1, rel_path, sanitizer.sha256_hex(data), len(data),
                {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 ".txt": "text/plain"}[ext],
                "{}", "pending", now,
            ),
        )
    return {"resume_id": resume_id, "version_id": version_id, "queued_parse": True}


def parse_version(version_id: str) -> dict:
    """执行解析(由 worker 调用)。返回解析摘要。"""
    conn = database.get_conn()
    row = conn.execute(
        "SELECT rv.*, r.user_id, r.name FROM resume_versions rv JOIN resumes r ON r.id=rv.resume_id WHERE rv.id=?",
        (version_id,),
    ).fetchone()
    if not row:
        return {"ok": False, "error": "version not found"}
    path = config.FILES_DIR / row["file_relative_path"]
    if not path.exists():
        _finish_parse(version_id, "{}", "failed", 0.0)
        return {"ok": False, "error": "file missing"}
    try:
        text = _extract_text(path, Path(row["file_relative_path"]).suffix)
        parsed = parse_resume_text(text)
    except Exception as e:  # 解析失败进入 needs_review,不吞异常细节
        _finish_parse(version_id, json.dumps({"error": str(e)}, ensure_ascii=False), "failed", 0.0)
        return {"ok": False, "error": "parse_failed"}
    conf_values = [f["confidence"] for f in parsed["fields"].values()] or [0.0]
    avg = round(sum(conf_values) / len(conf_values), 2)
    _finish_parse(version_id, json.dumps(parsed, ensure_ascii=False), parsed["parse_status"], avg)
    return {"ok": True, "status": parsed["parse_status"], "fields": len(parsed["fields"]), "confidence": avg}


def _finish_parse(version_id: str, parsed_json: str, status: str, confidence: float) -> None:
    with database.tx() as tx:
        tx.execute(
            "UPDATE resume_versions SET parsed_json=?, parse_status=?, confidence_summary=?, user_confirmed_at=NULL"
            " WHERE id=?",
            (parsed_json, status, confidence, version_id),
        )


def latest_parsed(user_id: str) -> dict | None:
    """取该用户最近一份已解析简历的结构化结果(供画像/技能/事实自动填充)。"""
    conn = database.get_conn()
    row = conn.execute(
        "SELECT rv.id AS version_id, rv.parsed_json, rv.parse_status, rv.confidence_summary,"
        " r.name AS resume_name, r.profile_type, r.id AS resume_id"
        " FROM resumes r JOIN resume_versions rv ON rv.id=r.current_version_id"
        " WHERE r.user_id=? AND rv.parsed_json IS NOT NULL AND rv.parsed_json <> '{}'"
        " ORDER BY rv.created_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if not row:
        return None
    parsed = json.loads(row["parsed_json"] or "{}")
    return {
        "version_id": row["version_id"],
        "resume_id": row["resume_id"],
        "resume_name": row["resume_name"],
        "resume_profile_type": row["profile_type"],
        "parse_status": row["parse_status"],
        "confidence_summary": row["confidence_summary"],
        "fields": parsed.get("fields", {}),
        "needs_review_keys": parsed.get("needs_review_keys", []),
    }


def field_values(latest: dict | None) -> dict:
    """把解析字段摊平成 {key: value},供画像/技能/事实使用。"""
    if not latest:
        return {}
    out = {}
    for k, v in (latest.get("fields") or {}).items():
        if isinstance(v, dict) and v.get("value") not in (None, "", [], {}):
            out[k] = v["value"]
    return out


def field_meta(latest: dict | None, key: str) -> dict:
    """字段元信息(置信度/证据/是否待确认),用于界面标注来源。"""
    if not latest:
        return {}
    return (latest.get("fields") or {}).get(key) or {}


# 可人工修正的字段白名单(避免任意键写入 parsed_json)
_EDITABLE_FIELDS = {
    "name", "phone", "email", "education", "skills", "certificates",
    "experience", "expected_city", "expected_salary",
}

# 列表等批量场景默认遮蔽的敏感字段
_MASKED_FIELDS = ("phone", "email")


def _load_owned_version(version_id: str, user_id: str, resume_id: str | None = None):
    """按 owner 校验版本:此前只按 version_id 取数据,任何客户端猜到 ID 就能改(越权)。"""
    conn = database.get_conn()
    row = conn.execute(
        "SELECT rv.parsed_json, rv.resume_id, r.user_id"
        " FROM resume_versions rv JOIN resumes r ON r.id = rv.resume_id"
        " WHERE rv.id=?",
        (version_id,),
    ).fetchone()
    if not row:
        raise ValueError("版本不存在")
    if row["user_id"] != user_id:
        raise ValueError("无权操作该简历版本")
    if resume_id and resume_id not in ("x", "") and row["resume_id"] != resume_id:
        raise ValueError("简历与版本不匹配")
    return row


def get_field_value(user_id: str, resume_id: str, version_id: str, field_key: str) -> dict:
    """按需返回单个字段明文(列表接口默认只给遮蔽值)。"""
    row = _load_owned_version(version_id, user_id, resume_id)
    fields = (json.loads(row["parsed_json"] or "{}").get("fields") or {})
    if field_key not in fields:
        raise ValueError("字段不存在")
    return {"field_key": field_key, "value": fields[field_key].get("value")}


def confirm_field(version_id: str, field_key: str, value, user_id: str | None = None,
                  resume_id: str | None = None) -> dict:
    """用户纠错:更新字段并标记 confirmed(PRD 5.2 验收)。"""
    if field_key not in _EDITABLE_FIELDS:
        raise ValueError(f"字段 {field_key} 不可编辑")
    row = _load_owned_version(version_id, user_id, resume_id)
    parsed = json.loads(row["parsed_json"] or "{}")
    fields = parsed.setdefault("fields", {})
    entry = fields.setdefault(field_key, {"confidence": 1.0, "evidence_ref": "用户修改"})
    if isinstance(value, str) and len(value) > 4000:
        raise ValueError("字段值过长(≤4000 字符)")
    entry["value"] = value
    entry["review_status"] = "confirmed"
    entry["confidence"] = 1.0
    entry["evidence_ref"] = (entry.get("evidence_ref") or "") + " | 用户确认"
    if parsed.get("needs_review_keys"):
        parsed["needs_review_keys"] = [k for k in parsed["needs_review_keys"] if k != field_key]
        if not parsed["needs_review_keys"] and all(
            f["review_status"] == "confirmed" for f in fields.values()
        ):
            parsed["parse_status"] = "parsed"
    with database.tx() as tx:
        tx.execute(
            "UPDATE resume_versions SET parsed_json=?, user_confirmed_at=? WHERE id=?",
            (json.dumps(parsed, ensure_ascii=False), database.utcnow(), version_id),
        )
    return parsed
