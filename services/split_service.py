"""文本分割服务:把整页岗位文字 / 简历经历切成结构化条目。

两种引擎,来源必须在结果里标明(用户明确要求:未配 Key 走规则兜底可以,
但界面必须写"规则匹配",禁止把规则结果冒充 AI 结果):

- engine="ai"   :已配置且调用成功。只做切分与归类,不补写内容;
                  每个字段回填前做"是否出现在原文"校验,未命中的标 low。
- engine="rule" :未配置 AI、AI 调用失败、或返回不可解析。用现有正则切分。
                  结果同样可用,但来源标注为规则。
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger("jobpilot.split")

_PROMPT_JOBS = """你在帮一个求职工具切分招聘页面的文本。规则:
1. 只做切分和字段归类,**不得补写、改写、推测**任何内容;
2. 每个字段的值必须是原文里出现过的连续文字,原样摘录;
3. 原文没有的字段一律填 null,不要猜;
4. 若整页只描述一个岗位,就只返回一条。

输出 JSON 数组,每项字段:
title(岗位名) company(公司名) city(城市) salary(薪资原文,如 11-20K·13薪)
experience(经验要求) degree(学历要求) description(该岗位的完整职责与要求原文)

只输出 JSON,不要解释。

文本:
"""

_PROMPT_RESUME = """你在帮一个求职工具把简历里的经历部分切分成条目。规则:
1. 只做切分和字段归类,**不得补写、改写、推测**;
2. 每个值必须是原文出现过的连续文字,原样摘录;
3. 原文没有的填 null;
4. 教育经历与工作经历分开,不要混。

输出 JSON 数组,每项字段:
kind(work|project|internship|education|campus) period(时间段原文)
org(公司或学校名) role(职位或专业) content(该段职责/成果原文)

只输出 JSON,不要解释。

文本:
"""


def _norm(s: str) -> str:
    """比对用:去掉空白与常见标点差异。"""
    return re.sub(r"[\s，,。.、;；:：\-–—|/()（）【】\[\]'\"“”‘’]+", "", s or "").lower()


def _grounded(value: str, source_norm: str) -> bool:
    """校验字段值确实来自原文(允许取前 24 字做包含判断,避免整段换行差异)。"""
    v = _norm(value)
    if not v:
        return True          # 空值不算编造
    return v[:24] in source_norm or v in source_norm


def _rule_split_jobs(text: str, page_title: str, page_url: str) -> list[dict]:
    from . import capture_service

    fields = capture_service.extract_fields(text, page_title, page_url)
    roles = capture_service.split_roles(fields["description_text"], fields["title"])
    out = []
    for i, r in enumerate(roles):
        if i == 0:
            out.append({
                "title": fields["title"], "company": fields["company_name"],
                "city": fields["city"], "salary": fields["salary"].get("display") or None,
                "experience": None, "degree": None,
                "description": fields["description_text"],
            })
        else:
            out.append({"title": r.get("title"), "company": fields["company_name"],
                        "city": fields["city"], "salary": None, "experience": None,
                        "degree": None, "description": r.get("body")})
    return [o for o in out if (o.get("title") or "").strip()]


def _rule_split_resume(text: str) -> list[dict]:
    from . import resume_service

    parsed = resume_service.parse_resume_text(text)
    raw = (parsed.get("fields") or {}).get("experience")
    # parse_resume_text 的每个字段是 {value, confidence, evidence_ref, review_status}
    # 包装结构。此前直接当列表读,于是走了"字符串兜底"分支,
    # 结果 period/org/role 全为 None(实测到的 bug)。
    entries = raw.get("value") if isinstance(raw, dict) else raw
    entries = entries or []
    out = []
    for e in entries:
        if isinstance(e, dict):
            out.append({"kind": e.get("kind") or "work", "period": e.get("period") or None,
                        "org": e.get("org") or None, "role": e.get("role") or None,
                        "content": "；".join(d for d in (e.get("details") or []) if d) or None})
        else:
            out.append({"kind": "work", "period": None, "org": None, "role": None,
                        "content": str(e) or None})
    return [o for o in out if any((o.get("content"), o.get("org"), o.get("role")))]


def configured() -> bool:
    """AI 是否已配置。不存在现成开关,按 base_url + model 判定。"""
    from . import ai_config_service

    cfg = ai_config_service.get_config() or {}
    return bool((cfg.get("base_url") or "").strip() and (cfg.get("model") or "").strip())


async def _ai_split(text: str, prompt_head: str) -> list[dict] | None:
    from . import ai_config_service

    # chat 是 async 且收 messages 列表(此前按同步+字符串写,会直接 TypeError)
    raw = await ai_config_service.chat(
        [{"role": "user", "content": prompt_head + text[:12000]}],
        max_tokens=2000, temperature=0.0)
    if not raw:
        return None
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return None
    try:
        arr = json.loads(m.group(0))
    except json.JSONDecodeError:
        log.info("AI 返回无法解析为 JSON 数组,回落规则引擎")
        return None
    return arr if isinstance(arr, list) and arr else None


async def split(kind: str, text: str, *, page_title: str = "", page_url: str = "") -> dict:
    """返回 {records, engine, note, grounded_warnings}。"""
    if kind not in ("jobs", "resume"):
        raise ValueError("kind 必须是 jobs 或 resume")
    text = (text or "").strip()
    if len(text) < 40:
        return {"records": [], "engine": "none", "note": "文本太短,无法分割",
                "grounded_warnings": []}

    engine, records, note = "rule", None, ""
    if configured():
        try:
            head = _PROMPT_JOBS if kind == "jobs" else _PROMPT_RESUME
            records = await _ai_split(text, head)
        except Exception as e:                      # AI 不可用不能阻断功能
            log.info("AI 分割异常,回落规则: %s", e)
            records = None
        if records is None:
            note = "AI 调用未成功，本次结果由规则引擎生成"
        else:
            engine = "ai"
    else:
        note = "未配置 AI，本次结果由规则引擎生成"

    if engine == "rule":
        records = (_rule_split_jobs(text, page_title, page_url) if kind == "jobs"
                   else _rule_split_resume(text))

    # AI 结果做"是否来自原文"校验:未命中的字段标出来,界面提示人工核对
    src = _norm(text)
    warnings: list[str] = []
    for i, rec in enumerate(records):
        if not isinstance(rec, dict):
            continue
        # kind 是分类标签(work/project/education…),不是原文引文。
        # 拿它做"是否来自原文"校验会四条全误报(实测如此)。
        ungrounded = [k for k, v in rec.items()
                      if k not in ("kind", "_review")
                      and isinstance(v, str) and v.strip() and not _grounded(v, src)]
        if ungrounded:
            rec["_review"] = ungrounded
            warnings.append(f"第 {i + 1} 条的 {'、'.join(ungrounded)} 未在原文中找到，请核对")

    records = [r for r in records if isinstance(r, dict)]
    return {"records": records, "engine": engine, "note": note,
            "grounded_warnings": warnings[:6]}
