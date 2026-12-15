"""采集会话:被动旁听页面自己发出的岗位列表接口响应。

设计取向(与"注入请求爬取"的区别):
- 不构造搜索请求、不猜城市码、不改 URL —— 用户自己在镜像里搜索、筛选、翻页;
- 只**旁听**该页面自身发出的响应,且仅当 URL 命中平台岗位接口白名单时才取响应体;
- 不读 Cookie、不读请求头、不落盘原始响应体,只提取岗位字段进入本机岗位库;
- 会话必须由用户显式开始/结束,有帧数与条数上限,遇到风控信号立即停止并交还用户。

平台协议风险由用户确认承担(见 collect_policy 记录),应用不伪装授权。
"""
from __future__ import annotations

import json
import re
import time

from ..db import database
from ..security import audit, sanitizer

MAX_BODY_BYTES = 2_000_000
MAX_ITEMS_PER_SESSION = 400


PLATFORMS = {
    "boss": {
        "label": "BOSS直聘",
        "hosts": ("zhipin.com",),
        # 页面自身发出的职位列表接口
        "patterns": (
            r"zhipin\.com/wapi/zpgeek/search/joblist",
            r"zhipin\.com/wapi/zpgeek/job/list",
            r"zhipin\.com/wapi/zpgeek/search/filter",
        ),
        "list_keys": ("jobList", "jobs", "list"),
    },
    "zhaopin": {
        "label": "智联招聘",
        "hosts": ("zhaopin.com",),
        "patterns": (
            r"zhaopin\.com/c/i/sou",
            r"zhaopin\.com/api/(job|search)",
            r"zhaopin\.com/.*?joblist",
        ),
        "list_keys": ("jobs", "jobList", "list", "data"),
    },
    "yupao": {
        "label": "鱼泡直聘",
        "hosts": ("yupao.com", "yupaojz.com"),
        "patterns": (
            r"yupao.*?/api/.*?(job|work)",
            r"yupao.*?(joblist|job_list|worklist)",
        ),
        "list_keys": ("data", "list", "rows", "jobs"),
    },
}

# 常见字段别名 → 统一字段(只取公开岗位信息,不取联系人/凭证类字段)
_FIELD_ALIASES = {
    "job_id": ("encryptJobId", "jobId", "id", "jobNumber", "positionId"),
    "title": ("jobName", "title", "positionName", "jobTitle", "name"),
    "salary": ("salaryDesc", "salary", "salaryStr", "salaryText", "wage"),
    "company": ("brandName", "companyName", "company", "enterpriseName", "orgName"),
    "city": ("cityName", "city", "workCity", "address"),
    "district": ("areaName", "districtName", "regionName"),
    "experience": ("experienceName", "experience", "workYear"),
    "degree": ("degreeName", "degree", "education"),
    "labels": ("jobLabels", "skillLabel", "skillTags", "tags", "labels", "positionLabel"),
    "stage": ("brandStageName", "financeStage", "stage"),
    "industry": ("brandIndustry", "industry", "industryName"),
    "scale": ("brandScaleName", "companySize", "scale"),
    # BOSS 详情接口字段是 postDescription,列表接口是 jobDescription;
    # 只认后者时,详情页采集的岗位描述整段丢失。
    "desc": ("postDescription", "jobDescription", "description", "jobDesc",
             "content", "jobDetail", "positionDesc", "jobInfo", "detail",
             "introduce", "intro"),
    "url": ("jobUrl", "url", "detailUrl", "encryptUrl"),
}


def _pick(obj: dict, keys: tuple):
    for k in keys:
        v = obj.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _find_lists(node, list_keys: tuple, depth: int = 0):
    """在响应 JSON 里定位岗位数组(容忍 data/zpData/result 等不同包装)。"""
    out = []
    if depth > 4:
        return out
    if isinstance(node, dict):
        for key in list_keys:
            val = node.get(key)
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                out.append(val)
        for val in node.values():
            out.extend(_find_lists(val, list_keys, depth + 1))
    elif isinstance(node, list):
        for val in node[:5]:
            out.extend(_find_lists(val, list_keys, depth + 1))
    return out


def normalize(platform: str, raw: dict) -> dict | None:
    """把接口记录映射为岗位字段;丢弃任何凭证/联系方式类内容。

    插件上报的记录**已经归一化**(字段名就是 desc/salary/company…),
    而这里此前只认原始字段名(postDescription/salaryDesc…),于是插件提取到的
    描述在入库时被丢掉 —— 实测:插件侧 desc 有完整职责,库里 description_text 为空。
    所以先认归一化字段名,再回退到原始别名。
    """
    cfg = PLATFORMS[platform]
    rec = {}
    for field, aliases in _FIELD_ALIASES.items():
        val = _pick(raw, (field,) + tuple(aliases))
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            val = "、".join(str(v) for v in val if v)[:300]
        rec[field] = str(val)[:6000] if field == "desc" else (
            str(val)[:600] if not isinstance(val, bool) else val)
    if not rec.get("title"):
        return None
    rec["source"] = cfg["label"]
    return rec


class CollectSession:
    """一次用户显式开启的采集会话。"""

    def __init__(self, platform: str, user_id: str):
        if platform not in PLATFORMS:
            raise ValueError(f"不支持的平台: {platform}")
        self.platform = platform
        self.user_id = user_id
        self.started_at = time.time()
        self.items: list[dict] = []
        self.seen_ids: set[str] = set()
        self.matched = 0
        self.bodies_ok = 0
        self.lists_found = 0
        self.matched_urls: list[str] = []
        self.sample_raw: dict = {}
        self.errors: list[str] = []
        self.active = True

    def matches(self, url: str) -> bool:
        cfg = PLATFORMS[self.platform]
        if not any(h in url for h in cfg["hosts"]):
            return False
        return any(re.search(p, url, re.I) for p in cfg["patterns"])

    def on_response(self, params: dict) -> str | None:
        """Network.responseReceived 回调;返回待取 body 的 requestId。"""
        if not self.active:
            return None
        resp = params.get("response") or {}
        url = resp.get("url") or ""
        if not self.matches(url):
            return None
        mime = (resp.get("mimeType") or "").lower()
        if "json" not in mime and "text" not in mime:
            return None
        size = resp.get("encodedDataLength") or 0
        if size and size > MAX_BODY_BYTES:
            self.errors.append(f"响应过大已跳过: {size}B")
            return None
        self.matched += 1
        if len(self.matched_urls) < 8:
            self.matched_urls.append(url[:140])
        return params.get("requestId")

    def ingest_body(self, body: str) -> int:
        """解析响应体并收集岗位记录。返回新增条数。"""
        try:
            obj = json.loads(body)
        except (json.JSONDecodeError, TypeError) as e:
            self.bodies_ok += 1
            if len(self.errors) < 6:
                self.errors.append(f"响应非 JSON 或解析失败: {e}; 前 60 字: {body[:60]!r}")
            return 0
        cfg = PLATFORMS[self.platform]
        lists = _find_lists(obj, cfg["list_keys"])
        self.bodies_ok += 1
        self.lists_found += len(lists)
        added = 0
        for lst in lists:
            for raw in lst:
                if not isinstance(raw, dict):
                    continue
                if len(self.items) >= MAX_ITEMS_PER_SESSION:
                    self.errors.append(f"已达单次采集上限 {MAX_ITEMS_PER_SESSION} 条,自动停止")
                    self.active = False
                    return added
                if not self.sample_raw and isinstance(raw, dict):
                    # 诊断用:保留首条原始记录,便于核对字段别名
                    self.sample_raw = {k: (str(v)[:40] if not isinstance(v, (list, dict)) else type(v).__name__)
                                       for k, v in raw.items()}
                rec = normalize(self.platform, raw)
                if not rec:
                    continue
                key = rec.get("job_id") or f"{rec.get('company')}|{rec.get('title')}|{rec.get('city')}"
                if key in self.seen_ids:
                    continue
                self.seen_ids.add(key)
                self.items.append(rec)
                added += 1
        return added

    def risk_signal(self, body: str) -> str | None:
        """识别风控/未登录状态:命中即停止会话,交还用户处理。"""
        try:
            obj = json.loads(body)
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(obj, dict):
            return None
        code = obj.get("code")
        msg = str(obj.get("message") or obj.get("msg") or "")
        if code in (31, 37) or "异常" in msg or "访问频繁" in msg or "安全校验" in msg:
            return f"平台返回限制信号(code={code}, message={msg[:40]}),采集已停止。请在镜像中手动处理后重试。"
        return None


# ------------------------------------------------------------------ 持久化
def import_items(user_id: str, platform: str, items: list[dict], page_url: str) -> dict:
    """把采集到的岗位写入本机库(用户主动导入语义)。"""
    from ..services import capture_service, job_service   # 局部导入避免循环依赖

    cfg = PLATFORMS[platform]
    conn = database.get_conn()
    src = conn.execute("SELECT id FROM sources WHERE code=?", (platform,)).fetchone()
    if not src:
        return {"imported": 0, "skipped": len(items), "note": f"数据源 {platform} 未初始化"}
    source_id = src["id"]
    now = database.utcnow()
    imported, skipped, failed = 0, 0, 0
    incomplete: list[dict] = []

    with database.tx(immediate=True) as tx:
        for rec in items:
            title = (rec.get("title") or "").strip()[:120]
            company = (rec.get("company") or "").strip()[:120]
            city = job_service._normalize_city(rec.get("city")) if rec.get("city") else None
            if not title or not company:
                skipped += 1
                continue
            # 四个字段必须齐全(用户明确要求):职位名称/职位描述/薪资/工作地点。
            # 缺字段的记录不入库,而是回报缺什么 —— 带空值入库会让用户
            # 在岗位详情里看到空白,比不入库更糟。
            missing = []
            if not title:
                missing.append("职位名称")
            # 描述必须"像正文":只有一串技能标签(TypeScript/CSS/Vue…)不算描述。
            # 实测详情面板还没渲染出职责时,抓到的就是这种标签块,入库后
            # 岗位详情里只有几个词,看着像坏了。
            desc_text = (rec.get("desc") or "").strip()
            has_prose = any(len(ln.strip()) >= 15 for ln in desc_text.split("\n"))
            if not desc_text or not has_prose:
                missing.append("职位描述")
            if not (rec.get("salary") or "").strip():
                missing.append("薪资")
            if not city:
                missing.append("工作地点")
            if missing:
                incomplete.append({"title": title or "(无标题)", "missing": missing})
                skipped += 1
                continue
            salary = job_service.parse_salary_text(rec.get("salary"))
            if salary["min"] is None and rec.get("salary"):
                salary = job_service.parse_salary_text(f"{rec['salary']} 元/月")
            labels = rec.get("labels") or ""
            desc_bits = [d for d in (rec.get("desc"), labels,
                                     rec.get("experience"), rec.get("degree"),
                                     rec.get("industry"), rec.get("scale")) if d]
            desc = "\n".join(str(d) for d in desc_bits)[:6000]
            track = "blue_collar" if _looks_blue(rec) else "white_collar"
            dkey = capture_service._dedupe(company, title, city, salary.get("period") or "negotiable")
            exists = tx.execute(
                "SELECT id, description_text FROM jobs WHERE dedupe_key=? AND status='active'",
                (dkey,)).fetchone()
            if exists:
                # 重复采集必须回写描述:此前只更新时间戳,于是第一次(描述为空)入库后,
                # 用户再采集一次也补不回岗位描述(实测:详情页描述整段丢失后无法修复)。
                old_desc = exists["description_text"] or ""
                if desc and len(desc) > len(old_desc):
                    tx.execute("UPDATE jobs SET description_text=?, content_hash=?,"
                               " last_seen_at=?, last_verified_at=?, updated_at=? WHERE id=?",
                               (desc, sanitizer.content_hash_text(desc), now, now, now, exists["id"]))
                else:
                    tx.execute("UPDATE jobs SET last_seen_at=?, last_verified_at=?, updated_at=? WHERE id=?",
                               (now, now, now, exists["id"]))
                skipped += 1
                continue
            tx.execute(
                "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
                " capture_channel, capture_host, capture_client, collect_method, title, company_name, career_track,"
                " location_json, salary_json, requirements_json, description_text,"
                " first_seen_at, last_seen_at, last_verified_at, source_confidence, content_hash, dedupe_key,"
                " is_demo, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sanitizer.new_id(), user_id, source_id, rec.get("job_id"), page_url or None,
                    "manual_import", None, capture_service.platform_for_host(
                        _host_of(page_url) if page_url else cfg["hosts"][0])[2],
                    "extension", "extension_api",
                    title, company, track,
                    json.dumps({"city": city, "district": rec.get("district")}, ensure_ascii=False),
                    json.dumps(salary, ensure_ascii=False),
                    json.dumps({"experience": rec.get("experience"), "degree": rec.get("degree")},
                               ensure_ascii=False),
                    desc, now, now, now, 0.9,
                    sanitizer.content_hash_text(desc or title), dkey, 0, "active", now, now,
                ),
            )
            imported += 1
    return {"imported": imported, "skipped": skipped, "failed": failed,
            "incomplete": incomplete[:20],
            "note": ("；".join(f"{x['title']} 缺 {'/'.join(x['missing'])}" for x in incomplete[:3])
                     if incomplete else "")}


def _looks_blue(rec: dict) -> bool:
    blob = " ".join(str(rec.get(k) or "") for k in ("title", "labels", "desc", "experience", "degree"))
    if re.search(r"(大专以下|不限学历|学历不限)", blob):
        return True
    return bool(re.search(r"(电工|焊工|木工|瓦工|叉车|普工|搬运|司机|安装|维修|工地|车间|学徒|"
                          r"包吃住|日结|元/天|元/日)", blob))


def _host_of(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url or "")
    return (m.group(1) if m else "").lower().replace("www.", "")
