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
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = docx.Document(str(file_path))
        # 关键:按 body 子元素的**文档顺序**遍历。此前"先全部段落、再全部表格",
        # 导致放在表格/文本框里的抬头(姓名、联系方式)被排到文末,
        # "第一行=姓名"的启发式于是抓到了正文里的「核心优势」。
        parts = []
        for child in document.element.body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                txt = Paragraph(child, document).text.strip()
                if txt:
                    parts.append(txt)
            elif tag == "tbl":
                for row in Table(child, document).rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
        return "\n".join(parts)
    raise ValueError(f"不支持的扩展名 {ext}")


# ─────────────────────────── 经历分段解析 ───────────────────────────
# 简历里的经历是"一段一段"的结构:小节标题 + 时间段行 + 若干描述行。
# 此前只按关键词抓单行,既丢了职责描述,也把教育经历混成了工作。
_SECTION_KINDS = {
    "项目经历": "project", "项目经验": "project", "主要项目": "project",
    "工作经历": "work", "工作经验": "work", "职业经历": "work", "任职经历": "work",
    "实习经历": "internship", "校园经历": "campus",
    "教育背景": "education", "教育经历": "education", "学习经历": "education",
}
# 注意:必须用 (?:a|b) 选择组。此前误写成字符类 [a|b],
# 它匹配的是"单个字符或 |",导致小节标题永远识别不出,所有经历都被记成 work。
_SECTION_RE = re.compile(
    r"^((" + "|".join(_SECTION_KINDS) + r"))\s*$")
_PERIOD_RE = re.compile(
    r"(20\d{2}\s*[.\-/年]\s*\d{1,2}\s*月?\s*(?:[-–—~至到]|到)\s*"
    r"(?:20\d{2}\s*[.\-/年]?\s*\d{0,2}\s*月?|至今|今|现在))")
# 量词用贪婪:非贪婪 {2,40}? 会在括号内的"集团"处提前收尾,
# 实测把"软通动力信息技术（集团）股份有限公司长沙分公司"切成
# org="软通动力信息技术（集团" + role="）股份有限公司…"。
_ORG_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9（）()·&/\s]{2,40}"
    r"(?:股份有限公司|有限公司|集团|公司|大学|学院|事业部|研究院|研究所|中心|银行|事务所))")
_ROLE_RE = re.compile(
    r"(工程师|开发|架构师|运维|交付|设计师|产品经理|项目经理|分析师|顾问|技术员|领班|班长|师傅|专员|主管|经理)")
# 明显不是姓名的行(小节标题/字段标签)
_NOT_NAME = re.compile(
    r"^(核心优势|个人总结|自我评价|技能|项目|工作|教育|实习|校园|基本信息|联系方式|"
    r"意向|求职|证书|荣誉|其他|概述)|^[\u4e00-\u9fa5]{2,6}[:：]$")


# 这些是"非经历"的小节标题:出现时只结束当前条目,不产生经历。
# 此前完全没有这个概念,于是「技能」标题和它后面的技能列表被当成
# 上一段工作的正文详情 —— 简历卡片上会出现"某公司 · 技能 · Python、FastAPI"这种错位。
_OTHER_SECTIONS = {
    "技能", "专业技能", "技能特长", "核心优势", "个人优势", "个人总结", "自我评价",
    "证书", "证书资格", "资质证书", "荣誉奖项", "获奖情况", "所获荣誉",
    "其他", "其他信息", "基本信息", "个人信息", "联系方式", "兴趣爱好",
    "语言能力", "求职意向", "期望职位", "期望工作",
}

# 个人信息行(标签: 值):同样只结束当前条目。
# 实测「期望城市: 深圳」「期望薪资: 22K-32K」会被当成上一段经历的第 2、3 条详情。
_META_LINE_RE = re.compile(
    r"^(姓名|性别|年龄|出生|生日|电话|手机|手机号|邮箱|邮箱地址|微信|"
    r"学历|教育|学位|毕业院校|毕业时间|专业|"
    r"期望城市|期望薪资|期望职位|期望行业|期望工作|求职意向|求职状态|"
    r"现居|现居住地|所在城市|籍贯|到岗时间|工作年限|工作地点)\s*[:：]")

# 单行式经历:"工作经历: 在X负责Y" —— 真实简历里很常见,此前一条都不产
_LABELED_EXP_RE = re.compile(
    r"^((?:工作|项目|实习|校园|教育|学习)经[历验]|(?:工作|项目)经验)\s*[:：]\s*(.+)$")


_SKILL_SEP_RE = re.compile(r"[,，、;；/|｜\n\r\t]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def normalize_skills(value) -> list[str]:
    """把技能统一成**列表**。

    实测问题:解析本身产出的是列表,但「修正」用的是单行输入框,
    用户点开又保存后,数组被写成了一个字符串 —— 界面上就出现
    `AgentDockerFastAPIGitKubernetesLinuxMySQLPostgreSQLPythonRedisSQLSpringVue`
    这样一个巨大的"技能"(截图里那串)。

    处理顺序:分隔符 → 词表反查 → 驼峰边界 → 原样单条。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            out.extend(normalize_skills(item))
        return list(dict.fromkeys(s for s in (x.strip() for x in out) if s))
    text = str(value).strip()
    if not text:
        return []

    parts = [p.strip() for p in _SKILL_SEP_RE.split(text) if p.strip()]
    if len(parts) > 1:
        return list(dict.fromkeys(parts))

    blob = parts[0]
    # 单个词却没有分隔符:先用技能词表反查能覆盖多少(最可靠,
    # 因为这些词本来就是词表命中的结果),覆盖不足再按驼峰切。
    if len(blob) > 20:
        hits = [v for v in SKILL_VOCAB if v.lower() in blob.lower()]
        covered = sum(len(h) for h in hits)
        if hits and covered >= len(blob) * 0.5:
            return sorted(dict.fromkeys(hits))
        split = [p.strip() for p in _CAMEL_RE.split(blob) if p.strip()]
        if len(split) > 1:
            return split
    return [blob]


def _split_exp_entries(lines):
    """把简历正文切成结构化经历条目。

    返回 [{kind, period, org, role, details}, ...];kind 为 project/work/education 等。
    """
    entries = []
    kind = "work"          # 未进入任何小节时的默认
    cur = None
    pending_period = ""
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s in _OTHER_SECTIONS or _META_LINE_RE.match(s):
            cur = None     # 结束当前条目,后面的内容不属于它
            continue
        head = _SECTION_RE.match(s)
        if head:
            kind = _SECTION_KINDS[head.group(1)]
            cur = None
            continue
        lm = _LABELED_EXP_RE.match(s)
        if lm:
            label, body = lm.group(1), lm.group(2).strip()
            cur = {"kind": _SECTION_KINDS.get(label, "work"), "period": "", "org": "",
                   "role": "", "details": []}
            detail = body
            pm2 = _PERIOD_RE.search(body)
            if pm2:
                cur["period"] = pm2.group(1).strip()
                detail = (body[:pm2.start()] + " " + body[pm2.end():]).strip(" -–—|·	,，")
            om = _ORG_RE.search(detail)
            if om:
                cur["org"] = om.group(1).strip()
                detail = (detail[:om.start()] + " " + detail[om.end():]).strip(" -–—|·	,，")
                tail = detail
                if tail and _ROLE_RE.search(tail) and len(tail) <= 40:
                    cur["role"] = tail[:40]
                    detail = ""
            if detail:
                cur["details"].append(detail[:2000])
            entries.append(cur)
            continue
        pm = _PERIOD_RE.search(s)
        if pm:
            # 过滤"男 | 26 岁 | 3 年+ 工作经验(2023.5 至今)"这类个人信息行:
            # 它们含时间段但不是经历条目,判断依据是同段里出现性别/年龄/年限标签
            if re.search(r"(男|女)\s*\||\d+\s*岁|年\+?\s*工作经验", s):
                continue
            period = pm.group(1).strip()
            rest = (s[:pm.start()] + " " + s[pm.end():]).strip(" -–—|·	")
            if not rest:
                # 时间段独占一行:真实简历里很常见
                #   2025.03 - 2026.05
                #   巴西 TIM 项目 | 生产环境安全加固 | 系统集成交付工程师
                # 此前会先造一条"只有时间段"的空条目,项目名再单独成一条,
                # 结果简历上出现一串孤零零的日期(用户截图里就是这样)。
                pending_period = period
                cur = None
                continue
            cur = {"kind": kind, "period": period, "org": "", "role": "", "details": []}
            om = _ORG_RE.search(rest)
            if om:
                cur["org"] = om.group(1).strip()
                tail = rest[om.end():].strip(" -–—|·	,，")
                if tail and _ROLE_RE.search(tail):
                    cur["role"] = tail[:40]
            elif rest:
                # 形如「2025.05 - 至今智能工单 Agent 系统」:时间段后直接是名称
                guess = rest.strip()
                if _ROLE_RE.search(guess):
                    cur["role"] = guess[:40]
                else:
                    cur["org"] = guess[:40]
            entries.append(cur)
            continue
        if cur is not None and len(cur["details"]) < 40:
            if _ROLE_RE.search(s) and not cur["role"] and len(s) <= 30:
                cur["role"] = s[:40]
            else:
                cur["details"].append(s[:2000])
        elif pending_period:
            # 上一行只有时间段:用它建条目,当前行作为该条目的内容
            cur = {"kind": kind, "period": pending_period, "org": "", "role": "", "details": []}
            pending_period = ""
            cur["details"].append(s[:2000])
            entries.append(cur)
    for e in entries:
        e["details"] = e["details"][:40]
    return entries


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

    # 姓名:在前 10 行里找"像人名"的短中文行,跳过小节标题与字段标签
    # (此前直接取第一行,遇到表头在表格里的简历就会把「核心优势」当姓名)
    for idx, cand in enumerate(lines[:10]):
        c = cand.strip()
        if not (2 <= len(c) <= 4):
            continue
        if not re.fullmatch(r"[\u4e00-\u9fa5·]{2,4}", c):
            continue
        if _NOT_NAME.search(c) or sanitizer.PHONE_RE.search(c) or "@" in c:
            continue
        if re.search(r"(优势|总结|评价|经历|背景|技能|证书|意向|信息|方式)", c):
            continue
        put("name", c, f"第{idx + 1}行: {c}", 0.75)
        break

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

    # 经历:按小节 + 时间段分段解析,保留职责描述与角色
    entries = _split_exp_entries(lines)
    if entries:
        put("experience", entries,
            f"分段解析出 {len(entries)} 段(项目 {sum(1 for e in entries if e['kind']=='project')} / "
            f"工作 {sum(1 for e in entries if e['kind'] in ('work','internship'))} / "
            f"教育 {sum(1 for e in entries if e['kind']=='education')})", 0.75)

    # 期望城市:覆盖「求职意向:长沙市(…)」「意向城市」「期望工作地」等真实写法
    # 先剔除括号内的补充说明(如"可接受出差与驻场"),否则会把说明当成城市名
    city_line = re.sub(r"[（(][^）)]*[)）]", "", text)
    for pat in (r"(?:求职意向|意向城市|期望城市|期望地点|意向工作地)\s*[:：]?\s*"
                r"([\u4e00-\u9fa5]{2,6}?)市",
                r"(?:求职意向|意向城市|期望城市)\s*[:：]?\s*([\u4e00-\u9fa5]{2,6})",
                r"(?:在|到)\s*([\u4e00-\u9fa5]{2,6})\s*(?:工作|就业)"):
        # 期望城市常常是多个:「期望城市：长沙市、广州市、杭州市、武汉市」。
        # 原实现只取第一个匹配就 break,画像里永远只有一个城市,
        # 匹配时会把广州的岗位误判成"不在期望城市内"(用户实际反馈)。
        # 按标签优先级扫描:专指城市的标签优先,最后才退到宽泛的「求职意向」。
        cities = []
        for label in ("期望城市", "意向城市", "期望地点", "意向工作地", "期望工作地", "求职意向"):
            span = re.search(label + r"[^:：\n]{0,8}[:：]?\s*([^\n]{2,80})", city_line)
            if not span:
                continue
            cand = re.split(r"(?:期望薪资|意向岗位|目标岗位|期望职位|期望行业"
                            r"|到岗|联系方式|电话|邮箱)", span.group(1))[0]
            got = []
            for tok in re.split(r"[、,，/;；|]+|\s{2,}", cand):
                mc = re.match(r"^([\u4e00-\u9fa5]{2,5})(?:市|省|地区)?$", tok.strip(" 　"))
                if not mc:
                    continue
                c = mc.group(1)
                if re.search(r"(社招|应届|全职|兼职|出差|驻场|岗位|职位|薪资|期望|开发|工程)", c):
                    continue
                if c not in got:
                    got.append(c)
            if got:
                cities = got
                break
        if cities:
            put("expected_city", "、".join(cities), city_line[:60], 0.8)
            break

    # 意向岗位:简历里通常直接写明,应优先于"城市+技能拼接"作为画像名称
    # 兼容 "求职意向：AI Agent 开发 / FDE" 这种写法(此前只认"意向岗位",于是
    # 整份简历都提不出意向,画像名退化成了"长沙市 Agent")
    m = re.search(r"(?:意向岗位|目标岗位|求职岗位|应聘岗位|求职意向|意向方向|求职方向|期望岗位)"
                  r"\s*[:：]?\s*([^\n|]{2,40})", city_line)
    if m:
        role = re.sub(r"[（(][^）)]*[)）]", "", m.group(1)).strip(" -–—/、,，")
        if role and not re.search(r"^\d", role):
            put("target_role", role[:40], m.group(0)[:40], 0.9)

    # 期望薪资:支持 12000~15000 元/月、22K-32K、400-500 元/天
    # 此前用 [^\n]{0,6} 连接标签与数值,贪婪匹配会吃掉数字前几位(12000→0)
    sal_pat = (r"(?:期望薪资|期望月薪|薪资要求|月薪|期望薪酬)\s*[:：]?\s*"
               r"([\d.]+\s*[Kk万千]?\s*(?:[-–—~至到]+)\s*[\d.]*\s*[Kk万千]?"
               r"(?:\s*元)?(?:\s*[/每]\s*[日天月年])?)")
    m = re.search(sal_pat, text)
    if m:
        put("expected_salary", re.sub(r"\s+", "", m.group(1)), m.group(0)[:40], 0.85)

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
            value = v["value"]
            # 技能/证书一律以列表形式给出:历史脏数据里存过一整串拼接值
            if k in ("skills", "certificates"):
                value = normalize_skills(value)
                if not value:
                    continue
            out[k] = value
    return out


def field_meta(latest: dict | None, key: str) -> dict:
    """字段元信息(置信度/证据/是否待确认),用于界面标注来源。"""
    if not latest:
        return {}
    return (latest.get("fields") or {}).get(key) or {}


# 可人工修正的字段白名单(避免任意键写入 parsed_json)
_EDITABLE_FIELDS = {
    "name", "phone", "email", "education", "skills", "certificates",
    "experience", "expected_city", "expected_salary", "target_role",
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
    # 技能/证书:单行输入框保存时会把数组压成字符串,这里存之前先拆回列表,
    # 否则下一次打开又是一整串。
    if field_key in ("skills", "certificates"):
        value = normalize_skills(value)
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
