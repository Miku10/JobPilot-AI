"""浏览器书签采集(user capture)。

工作方式:用户在自己的浏览器里打开岗位页面,点击书签,由**用户本人**把当前页面的
可见正文交给本机应用。

合规边界(交付包 docs03 / PRD 3.2):
- 不读取、不上传、不保存 Cookie/LocalStorage/SessionStorage/请求头;
  书签向 127.0.0.1 发请求时,浏览器只会附带 127.0.0.1 自身的 cookie,平台会话不会外流;
- 仅采集用户当前正在查看的单个页面,不做批量抓取、不遍历列表接口、不绕过验证码与风控;
- 每条采集记录来源主机、原始链接、采集时间与"平台许可待确认"的授权依据;
- 需要本机令牌校验,避免任意网页向本地库写入。
"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlparse

from .. import config
from ..db import database
from ..security import audit, sanitizer
from . import job_service

# 主机名 -> 数据源(与 sources 目录 code 对齐)
HOST_SOURCE_MAP = {
    "zhaopin.com": "zhaopin",
    "lagou.com": "zhaopin",
    "liepin.com": "zhaopin",
    "zhipin.com": "boss",
    "yupao.com": "yupao",
    "yupaojz.com": "yupao",
    "job.mohrss.gov.cn": "mohrss_public",
    "mohrss.gov.cn": "mohrss_public",
}

SOURCE_NAME = {
    "zhaopin": "智联招聘",
    "boss": "BOSS直聘",
    "yupao": "鱼泡直聘",
    "mohrss_public": "中国公共招聘网",
    "manual": "用户浏览器采集",
}

AUTH_BASIS = ("用户本人主动采集当前页面可见内容;平台侧第三方工具许可待确认,"
              "仅用于个人求职辅助,不再分发")

_TITLE_HINTS = ("岗位职责", "职位描述", "任职要求", "工作职责", "薪资", "工作经验", "学历")


def platform_for_host(host: str) -> tuple[str, str, str]:
    """返回 (source_code, source_name, normalized_host)。"""
    h = (host or "").lower().replace("www.", "")
    for suffix, code in HOST_SOURCE_MAP.items():
        if h.endswith(suffix) or h == suffix:
            return code, SOURCE_NAME[code], h
    return "manual", "用户浏览器采集", h


def _clean_text(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", text or "")
    text = re.sub(r"[ \t\u3000]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[: config.CAPTURE_MAX_CHARS]


def _guess_title(text: str, page_title: str) -> str:
    """页面标题通常形如「岗位名-公司名/招聘」;失败时取正文首行。"""
    pt = (page_title or "").strip()
    if pt:
        for sep in ("-", "|", "_", "·", "—", "»", ">", "「"):
            if sep in pt:
                head = pt.split(sep)[0].strip()
                if 2 <= len(head) <= 60 and not re.search(r"招聘网站|人才网|求职|招聘$", head):
                    return head
        if 2 <= len(pt) <= 60:
            return pt
    for line in (text or "").splitlines():
        line = line.strip()
        if 2 <= len(line) <= 40 and not re.search(r"\d|http|©|Cookie", line):
            return line
    return "未识别岗位"


_CITY_LINE_RE = re.compile(r"^([\u4e00-\u9fa5]{2,4})(?:市)?[·\-|](.+)$")
_COMPANY_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9（）()]{2,30}?"
    r"(?:有限公司|股份有限公司|集团|科技公司|信息科技|数据服务|服务有限公司))")


def _guess_city(text: str) -> str | None:
    """岗位页常见格式:「城市·区·商圈」独立成行,取第一段作为城市。"""
    for line in (text or "").splitlines():
        line = line.strip()
        if not (2 <= len(line) <= 30) or "·" not in line:
            continue
        m = _CITY_LINE_RE.match(line)
        if m:
            head = m.group(1)
            # 排除"南山区/科技园"这类区划开头(带区/县/镇/街/路/巷的段不作为城市)
            if not re.search(r"^[\u4e00-\u9fa5]{2,4}(新区)$", head):
                return job_service._normalize_city(head + "市")
    m = re.search(r"(工作城市|城市|地点|地区)[:：]\s*([\u4e00-\u9fa5]{2,8})", text or "")
    if m:
        return job_service._normalize_city(m.group(2))
    return None


def _guess_company_from_title(page_title: str) -> str:
    """页面标题形如「岗位-公司-平台」时才取,且**必须像公司名**。

    实测教训:BOSS 标题是「长沙招聘」-2026年长沙人才招聘信息 - BOSS直聘,
    按第二段切会得到"2026年长沙人才招聘信息",被当成公司名入库(用户截图里正是这个)。
    因此要求候选含真实公司后缀,否则宁可不填(空比错好)。
    """
    parts = [p.strip() for p in re.split(r"[-–—_|]", page_title or "") if p.strip()]
    for cand in parts[1:3]:
        if not (2 <= len(cand) <= 40):
            continue
        if re.search(r"(BOSS|直聘|猎聘|智联招聘|前程无忧|鱼泡|拉勾|首页|招聘网)", cand):
            continue
        if re.search(r"(有限公司|股份有限公司|集团|公司|科技|信息技术|网络|银行|"
                     r"事务所|研究院|研究所|电子|医疗|制药|能源|教育)", cand):
            return cand
    return ""


def _guess_company_from_text(text: str) -> str:
    """从正文找公司行:必须是**带公司后缀的独立短行**。

    此前只要含"科技"就算,于是把城市行「深圳·南山区·科技园」当成了公司名
    (实测同一页面抓两次,一次得到"某某智能科技",一次得到"深圳·南山区·科技园",
    公司维度不稳 → 去重失效 → 同一个岗位入库两条)。
    """
    for line in (text or "").splitlines()[:60]:
        s = line.strip(" \t-–—|、,，")
        if not (2 < len(s) <= 40):
            continue
        # 含中点的是地址/城市行,不是公司名
        if "·" in s or "•" in s:
            continue
        if re.search(r"(有限公司|股份有限公司|集团|银行|事务所|研究院|研究所|工作室|中心)", s):
            if not re.search(r"(要求|职责|描述|任职|岗位|信息)", s):
                return s
    return ""


def _guess_company(text: str, page_title: str) -> str:
    """公司信息块:优先标签后的值,其次公司名形态匹配,最后用页面标题兜底。

    注意裁掉融资状态/规模等尾巴(如「深芯科技有限公司 已上市 500-999人」)。
    """
    m = re.search(r"(?:公司全称|企业名称|公司名称|单位)[:：]\s*([^\n]{2,60})", text or "")
    if m:
        return _trim_company(m.group(1))
    m = re.search(r"公司信息\s*\n\s*([^\n]{2,60})", text or "")
    if m:
        cand = _trim_company(m.group(1))
        if cand:
            return cand
    m = _COMPANY_RE.search(text or "")
    if m:
        return _trim_company(m.group(1))
    pt = page_title or ""
    for sep in ("-", "|", "_", "·", "—"):
        if sep in pt:
            tail = pt.split(sep, 1)[1].strip()
            if 2 <= len(tail) <= 40 and not re.search(r"招聘|求职|人才|Job|职位", tail):
                return _trim_company(tail)
    return ""


# 融资状态/规模/行业等尾巴,出现在公司名后面时截断
_COMPANY_TAIL_RE = re.compile(
    r"(?:已上市|未上市|不需要融资|天使轮|A轮|B轮|C轮|D轮及以上|上市公司|"
    r"\d{1,4}[-–]\d{1,4}人|\d{1,3}人以上|少于\d{1,3}人|"
    r"[^\s]{2,12}(?:行业|领域)(?:·.+)?).*")


def _trim_company(raw: str) -> str:
    s = re.sub(r"\s+", " ", (raw or "").strip())
    if not s:
        return ""
    s = _COMPANY_TAIL_RE.sub("", s).strip()
    # 仍残留分隔符时取第一段
    s = re.split(r"[·|/]", s)[0].strip()
    return s[:60]


def extract_fields(text: str, page_title: str, page_url: str) -> dict:
    """从页面正文提取岗位字段(复用与手动导入相同的解析规则,不依赖站点私有 DOM)。"""
    parsed = job_service._parse_job_text(text or "")
    title = (parsed.get("title") or "").strip() or _guess_title(text, page_title)
    # 标题里常混进"要求:"/"职责:"等后缀,清掉
    title = re.sub(r"\s*(要求|职责|职位描述|JD|任职资格)\s*[:：]?\s*$", "", title).strip()

    company = ((parsed.get("company_name") or "").strip()
               # 顺序很重要:正文里的结构化"公司信息"块最可靠,
               # 页面标题和整页扫行都可能把城市/栏目当成公司名。
               or _guess_company(text, page_title)
               or _guess_company_from_title(page_title)
               or _guess_company_from_text(text))

    salary = job_service.parse_salary_text(parsed.get("salary_text"))
    if salary["min"] is None:
        m = re.search(r"(\d[\d,\.]*\s*[-–~]\s*\d[\d,\.]*\s*[kK万千]?\s*元?\s*[/每]?\s*[日天月年]?)"
                      r"|(?:月薪|薪资|待遇)[:：]?\s*([\d,\.]+\s*[kK万千]?\s*元?\s*[/每]?\s*[日天月年]?)",
                      text or "")
        if m:
            salary = job_service.parse_salary_text(m.group(1) or m.group(2))
    # 「25-35K」这类写法默认月薪(招聘站惯例),并补展示单位
    if salary["min"] and salary.get("period") == "negotiable":
        if re.search(r"\d\s*[kK千]\b|\d\s*[kK千]\s*[-–~]|\d+\s*[-–~]\s*\d+\s*[kK千]", text or ""):
            salary["period"] = "month"
    if salary["min"] and salary.get("display"):
        disp = salary["display"].strip()
        has_k = bool(re.search(r"[kK千]|万", disp))
        suffix = {
            "day": ("/天", " 元/天"), "month": ("/月", " 元/月"),
            "year": ("/年", " 元/年"), "hour": ("/时", " 元/时"),
        }.get(salary.get("period"))
        if suffix and not re.search(r"[/每]\s*[日天月年时]$", disp):
            disp += suffix[0] if has_k else suffix[1]
        salary["display"] = disp

    city = _normalize_city_from_text(parsed.get("city"), text, page_url)
    track = parsed.get("career_track") or "unknown"

    # 描述:先按岗位职责关键词定位起点,再清洗掉标签/按钮噪声
    desc = text or ""
    idx = max(desc.find(h) for h in _TITLE_HINTS)
    if idx > 200:
        desc = desc[max(0, idx - 200):]
    desc = clean_description(desc)

    return {
        "title": title[:120],
        "company_name": company[:120],
        "career_track": track,
        "city": city,
        "salary": salary,
        "description_text": desc[:6000],
        "blue_collar_terms": parsed.get("blue_collar_terms"),
    }


def _normalize_city_from_text(city: str | None, text: str, page_url: str) -> str | None:
    """城市优先级:正文标签 > 「城市·区·商圈」行 > URL 查询参数。

    注意:绝不把"南山区/科技园"这类区划当成城市(旧规则会误判成"南山市")。
    """
    if city:
        return job_service._normalize_city(city)
    guessed = _guess_city(text)
    if guessed:
        return guessed
    q = urlparse(page_url or "").query
    m = re.search(r"(?:city|area|dq|addr)=([^&]+)", q)
    if m:
        from urllib.parse import unquote
        val = unquote(m.group(1))
        if re.search(r"^[\u4e00-\u9fa5A-Za-z]{1,12}$", val):
            return job_service._normalize_city(val)
    return None


# ─────────────────── 描述清洗与多岗位拆分 ───────────────────
# 页面可见文字里混着大量非描述内容:行业标签、公司规模/融资、按钮文案、
# 以及"一个页面写了多个岗位"的情况(实测:中级+高级平台运维工程师被合成一条)。
_NOISE_LINE_RE = re.compile(
    r"^(?:[\u4e00-\u9fa5A-Za-z0-9/·]{2,12}|收藏|分享|举报|查看|立即|投递|申请|关注|点赞|"
    r"\d+[\-–~]\d+[Kk万千]?[元/日天月年]*|经验不限|学历不限|全职|兼职|招聘)$")
_NOISE_KEYWORDS = ("我要招聘", "我要找工作", "登录", "注册", "APP", "下载", "无障碍",
                   "公司简介", "联系我们", "友情链接", "©", "ICP", "营业执照")
_ROLE_HEAD_RE = re.compile(
    r"^((?:初级|中级|高级|资深|主任|首席|见习|实习)?[\u4e00-\u9fa5A-Za-z0-9 /+（）()·]{2,28}?"
    r"(?:工程师|专员|经理|开发|设计师|运维|顾问|主管|架构师|技术员|师傅|领班|班长))"
    r"\s*(?:要求|职责|职位描述|JD)?\s*[:：]?\s*$")


def clean_description(raw: str) -> str:
    """去掉标签行/按钮文案/联系方式等噪声,保留岗位职责正文。"""
    kept, seen_blank = [], 0
    for line in (raw or "").splitlines():
        s = line.strip(" \t-–—|·、,，")
        if not s:
            seen_blank += 1
            if seen_blank <= 1 and kept:
                kept.append("")
            continue
        seen_blank = 0
        if len(s) <= 12 and _NOISE_LINE_RE.match(s):
            continue                       # 纯标签/按钮行
        if any(k in s for k in _NOISE_KEYWORDS) and len(s) < 30:
            continue
        kept.append(s)
    out = "\n".join(kept).strip()
    return re.sub(r"\n{3,}", "\n\n", out)[:6000]


def split_roles(text: str, fallback_title: str) -> list:
    """识别"一个页面里多个岗位"的情况。

    返回 [{title, body}, ...];未识别到多岗位时返回单元素列表。
    """
    lines = (text or "").splitlines()
    heads = []
    for i, line in enumerate(lines):
        m = _ROLE_HEAD_RE.match(line.strip())
        if m:
            title = re.sub(r"\s*(要求|职责|职位描述|JD)\s*[:：]?\s*$", "", m.group(1)).strip()
            if len(title) >= 3 and not any(title == h["title"] for h in heads):
                heads.append({"title": title, "start": i, "body": ""})
    if len(heads) < 2:
        return [{"title": fallback_title, "body": text}]
    for idx, h in enumerate(heads):
        end = heads[idx + 1]["start"] if idx + 1 < len(heads) else len(lines)
        h["body"] = "\n".join(lines[h["start"]:end]).strip()
        h.pop("start", None)
    return heads


def preview_fields(text: str, page_title: str = "", page_url: str = "") -> dict:
    """只解析不入库:供采集器预览,用户可修改后再保存。"""
    clean = _clean_text(text)
    if len(clean) < 20:
        raise ValueError("页面正文过短,无法识别岗位信息(请在岗位详情页全选复制)")
    fields = extract_fields(clean, page_title, page_url)
    host = urlparse(page_url).hostname if page_url else ""
    source_code, source_name, norm_host = platform_for_host(host) if host else ("manual", "用户粘贴采集", "")
    return {
        "ok": True,
        "title": fields["title"],
        "company_name": fields["company_name"],
        "city": fields["city"],
        "career_track": fields["career_track"],
        "salary": fields["salary"],
        "salary_display": fields["salary"].get("display"),
        "description_text": fields["description_text"],
        "blue_collar_terms": fields.get("blue_collar_terms"),
        "source_code": source_code,
        "source_name": source_name,
        "capture_host": norm_host,
        "page_url": page_url or None,
        "text_length": len(clean),
        "confidence_notes": _confidence_notes(fields),
        "roles": split_roles(fields["description_text"], fields["title"]),
    }


def _confidence_notes(fields: dict) -> list[str]:
    """指出哪些字段没识别出来,提示用户补填(而不是假装完整)。"""
    notes = []
    if not fields.get("company_name"):
        notes.append("未识别到公司名,建议补填")
    if not fields.get("city"):
        notes.append("未识别到城市,建议补填")
    if not fields.get("salary", {}).get("min"):
        notes.append("未识别到薪资,将显示为面议")
    if fields.get("career_track") in (None, "unknown"):
        notes.append("职业类型未识别,按白领处理,可修改")
    return notes


def capture_job(user_id: str, payload: dict) -> dict:
    """书签/采集器入口。payload: {token, page_url, page_title, text, attested, channel, overrides}"""
    if not payload.get("attested"):
        raise ValueError("缺少用户确认(attested):需由用户主动提交当前页面内容")
    channel = payload.get("channel") if payload.get("channel") in (
        "bookmarklet", "paste", "field_form") else "bookmarklet"
    overrides = payload.get("overrides") or {}
    page_url = (payload.get("page_url") or "").strip()
    if page_url:
        try:
            page_url = sanitizer.validate_source_url(page_url)
        except ValueError as e:
            raise ValueError(f"POLICY_BLOCKED: {e}")
    elif channel == "bookmarklet":
        raise ValueError("缺少页面地址")

    raw_text = _clean_text(payload.get("text") or "")
    if len(raw_text) < 20:
        raise ValueError("页面正文过短,无法识别岗位信息(请在岗位详情页全选复制,或在书签采集后重试)")

    host = urlparse(page_url).hostname or "" if page_url else ""
    if host:
        source_code, source_name, norm_host = platform_for_host(host)
    else:
        source_code, source_name, norm_host = "manual", "用户粘贴采集", ""
    # 插件会显式带站点名称(用户可改):未收录的站点也能正确标来源
    user_site = (payload.get("site_name") or "").strip()
    if user_site:
        source_name = user_site
    client = (payload.get("client") or "").strip() or None
    conn = database.get_conn()
    src = conn.execute("SELECT id FROM sources WHERE code=?", (source_code,)).fetchone()
    if not src:
        raise ValueError(f"数据源 {source_code} 未初始化")
    source_id = src["id"]

    fields = extract_fields(raw_text, payload.get("page_title") or "", page_url)

    # 插件在详情区直接读到的字段优先于"整页猜测":BOSS/智联 常见"左列表+右详情"同屏,
    # 整页取文字会把列表项混进来,而详情区的选择器是准的。
    pf = payload.get("page_fields") or {}
    if isinstance(pf, dict):
        if isinstance(pf.get("title"), str) and pf["title"].strip():
            fields["title"] = pf["title"].strip()[:120]
        if isinstance(pf.get("company_name"), str) and pf["company_name"].strip():
            fields["company_name"] = pf["company_name"].strip()[:120]
        if isinstance(pf.get("salary_text"), str) and pf["salary_text"].strip():
            fields["salary"] = job_service.parse_salary_text(pf["salary_text"].strip())
        if isinstance(pf.get("city"), str) and pf["city"].strip():
            city_hint = re.sub(r"(·.*|市|区.*)$", "", pf["city"].strip())
            if 2 <= len(city_hint) <= 6:
                fields["city"] = city_hint
        # 岗位描述:BOSS 详情页正文是字体混淆的,DOM 取到的是空/乱码;
        # 插件从详情接口拿到的 postDescription 才是明文。
        if isinstance(pf.get("description_text"), str) and pf["description_text"].strip():
            api_desc = pf["description_text"].strip()[:6000]
            cur = (fields.get("description_text") or "").strip()
            # 只在接口正文更长时采用,避免把已经拿到的内容覆盖掉
            if len(api_desc) > len(cur):
                fields["description_text"] = api_desc

    # 字体混淆兜底:BOSS 的薪资数字用自定义字形渲染,DOM 取到的字形可能被解析成 0
    # (实测入库成「00-00K·00薪」)。全 0 一律按"未识别"处理 —— 错数字比空值危害大。
    sal = fields.get("salary") or {}
    disp = str(sal.get("display") or "")
    if (sal.get("min") in (0, None) and sal.get("max") in (0, None)) or (
            disp and not re.search(r"[1-9]", disp)):
        fields["salary"] = {"min": None, "max": None, "period": "negotiable", "display": ""}

    # 用户在预览里改过的字段优先(解析不准时不必放弃这条数据)
    # 注:多岗位拆分放在覆盖之后,避免用户手改的标题被拆散
    for key in ("title", "company_name", "city", "career_track"):
        val = overrides.get(key)
        if isinstance(val, str) and val.strip():
            fields[key] = val.strip()
    if isinstance(overrides.get("description_text"), str) and overrides["description_text"].strip():
        fields["description_text"] = overrides["description_text"].strip()
    if isinstance(overrides.get("salary_text"), str) and overrides["salary_text"].strip():
        fields["salary"] = job_service.parse_salary_text(overrides["salary_text"])
    if fields["career_track"] in (None, "", "unknown"):
        fields["career_track"] = "white_collar"

    # 列表页守卫:整页拼接的内容不入库(用户手改过字段时放行)
    if not overrides:
        why = looks_like_listing_page(fields["description_text"],
                                      payload.get("page_title") or "", page_url or "")
        if why:
            return {"ok": False, "error_code": "NEED_JOB_DETAIL", "message": why,
                    "hint": "在列表页点开具体岗位,进入职位详情页后再次采集即可。",
                    "page_title": (payload.get("page_title") or "")[:80]}

    # 一页多岗位:必须在写库**之前**切分,否则主记录会保留
    # "中级+高级"的合并正文,标题也仍是页面标题(实测到的错误)。
    role_split = [] if overrides else split_roles(fields["description_text"], fields["title"])
    if len(role_split) > 1:
        fields["title"] = (role_split[0].get("title") or fields["title"])[:120]
        fields["description_text"] = (role_split[0].get("body") or fields["description_text"])[:6000]

    now = database.utcnow()
    dedupe = _dedupe(fields["company_name"], fields["title"], fields["city"],
                    fields["salary"].get("period") or "negotiable", norm_host)

    with database.tx(immediate=True) as tx:
        dup = tx.execute("SELECT id, status, capture_channel FROM jobs WHERE dedupe_key=? AND status='active'",
                        (dedupe,)).fetchone()
        if dup:
            tx.execute("UPDATE jobs SET last_seen_at=?, last_verified_at=?, updated_at=?,"
                       " description_text=?, source_url=?, capture_channel=?, capture_host=?,"
                       " capture_client=? WHERE id=?",
                       (now, now, now, fields["description_text"], page_url or None,
                        channel, norm_host or None, client, dup["id"]))
            job_id, status = dup["id"], "updated"
        else:
            job_id = sanitizer.new_id()
            tx.execute(
                "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
                " capture_channel, capture_host, capture_client, title, company_name,"
                " career_track, category_code,"
                " location_json, salary_json, requirements_json, blue_collar_terms_json, description_text,"
                " published_at, first_seen_at, last_seen_at, last_verified_at, source_confidence,"
                " content_hash, dedupe_key, is_demo, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id, user_id, source_id, None, page_url or None, "manual_import",
                    channel, norm_host or None, client,
                    fields["title"], fields["company_name"], fields["career_track"], None,
                    json.dumps({"city": fields["city"]}, ensure_ascii=False),
                    json.dumps(fields["salary"], ensure_ascii=False), "{}",
                    json.dumps(fields["blue_collar_terms"], ensure_ascii=False)
                    if fields.get("blue_collar_terms") else None,
                    fields["description_text"], None, now, now, now, 0.8,
                    sanitizer.content_hash_text(fields["description_text"]), dedupe, 0, "active", now, now,
                ),
            )
            status = "captured"

    audit.log_action(user_id, "job.capture", "job", job_id,
                     detail=f"host={norm_host} source={source_name} title={fields['title'][:40]}",
                     actor="user")

    # 采集即匹配 —— 已改为由调用方排入**完整分析链**
    # (main.py 的 _enqueue_analysis:画像→匹配→差距→市场→解读)。
    # 这里再单独排一条 job_match 只会让同一个岗位被匹配两遍。

    # 一页多岗位(实测:中级+高级平台运维工程师)时,第 2 段起分别入库
    extra_jobs = []
    if len(role_split) > 1:
        for r in role_split[1:6]:
            r_fields = dict(fields)
            r_fields["title"] = (r.get("title") or fields["title"])[:120]
            r_fields["description_text"] = (r.get("body") or fields["description_text"])[:6000]
            r_dedupe = _dedupe(r_fields["company_name"], r_fields["title"], r_fields["city"],
                               r_fields["salary"].get("period") or "negotiable", norm_host)
            with database.tx(immediate=True) as tx:
                if tx.execute("SELECT 1 FROM jobs WHERE dedupe_key=? AND status='active'",
                              (r_dedupe,)).fetchone():
                    continue
                rid = sanitizer.new_id()
                tx.execute(
                    "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
                    " capture_channel, capture_host, capture_client, title, company_name, career_track,"
                    " location_json, salary_json, requirements_json, description_text,"
                    " first_seen_at, last_seen_at, last_verified_at, source_confidence, content_hash,"
                    " dedupe_key, is_demo, status, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, user_id, source_id, None, page_url or None, "manual_import",
                     channel, norm_host or None, client, r_fields["title"], r_fields["company_name"],
                     r_fields["career_track"],
                     json.dumps({"city": r_fields["city"]}, ensure_ascii=False),
                     json.dumps(r_fields["salary"], ensure_ascii=False), "{}",
                     r_fields["description_text"], now, now, now, 0.8,
                     sanitizer.content_hash_text(r_fields["description_text"]), r_dedupe,
                     0, "active", now, now),
                )
            extra_jobs.append({"job_id": rid, "title": r_fields["title"]})

    return {
        "ok": True,
        "job_id": job_id,
        "status": status,
        "extra_roles": extra_jobs,
        "title": fields["title"],
        "company_name": fields["company_name"],
        "city": fields["city"],
        "salary_display": fields["salary"].get("display"),
        "career_track": fields["career_track"],
        "source_name": source_name,
        "capture_host": norm_host,
        "capture_client": client,
        "authorization_basis": AUTH_BASIS,
        # 分析链由调用方(main.py 的 _enqueue_analysis)在入库后统一排队,
        # 所以这里恒为 True:采集完成 = 分析已排队,不需要用户再点。
        "matched_queued": True,
        "note": ("已采集到本机岗位库,并已排队自动分析;平台第三方工具许可待确认,仅用于个人求职辅助。"
                 if status == "captured" else "该岗位已存在,已更新采集时间与来源,并重新排队分析。"),
    }


def looks_like_listing_page(text: str, page_title: str, page_url: str) -> str:
    """判断采集内容是不是"列表/搜索页"而非单个岗位详情页。

    实测:在智联列表页采集会得到标题「长株潭热门职位招聘 2026年热门职位招聘信息」、
    公司为空、地点"未填写",描述是多个岗位要求的拼接 —— 存进库就是垃圾数据。
    宁可拒收并提示用户打开详情页。
    """
    title = (page_title or "").strip()
    url = (page_url or "").lower()
    t = text or ""

    # 只保留强证据:页面自己写了"未填写",或出现 3 个以上岗位段且公司为空。
    # 注意:不能用页面标题/URL 判断 —— BOSS 正常页面是"左列表+右详情"同屏,
    # 标题往往是通用的招聘信息标题,按标题判会误杀(实测踩过)。
    if re.search(r"(用工方|公司|地点|薪资)\s*未填写", t[:800]):
        return "页面显示'用工方/地点未填写',这是列表页占位内容"
    roles = split_roles(t, title)
    if len(roles) >= 3:
        return f"页面包含 {len(roles)} 个岗位,疑似列表页;请分别打开岗位详情页采集"
    return ""



def _dedupe(company: str, title: str, city: str | None, period: str, host: str = "") -> str:
    """去重键以**公司**为主维度。

    公司抓不到时用来源站点补位:否则不同公司的同名岗位会算出同一个键而互相覆盖
    (实测:同一页面的中级/高级平台运维工程师都缺公司,曾被当成重复)。
    """
    norm_company = re.sub(r"(有限公司|股份|集团|（.*?）|\(.*?\))", "", company or "").strip().lower()
    if not norm_company:
        norm_company = f"@{(host or 'unknown').lower()}"
    raw = f"{norm_company}|{(title or '').strip().lower()}|{city or ''}|{period}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def capture_history(user_id: str, limit: int = 20) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT j.id, j.title, j.company_name, j.source_url, j.capture_host, j.last_seen_at,"
        " s.name AS source_name FROM jobs j LEFT JOIN sources s ON s.id=j.source_id"
        " WHERE j.user_id=? AND j.capture_channel='bookmarklet' ORDER BY j.last_seen_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------- 书签生成
#
# 顺序至关重要:必须在**任何模态框之前**打开桥页窗口。
# Chrome 的瞬时用户激活(transient activation)会被 alert/confirm 消耗,
# 激活过期后 window.open 会被弹窗拦截器挡掉 —— 上一版"点了书签没反应"就是这个原因。
# 因此确认与预览环节整体移到桥页完成,书签这边只负责:取正文 → 开窗口 → 投递。
_BOOKMARKLET_JS = r"""javascript:(function(){
  var TOKEN = "__TOKEN__";
  var ENDPOINT = "__ENDPOINT__";
  var INBOX = "__INBOX__";
  var INBOX_ORIGIN = "__INBOX_ORIGIN__";

  function pickText(){
    var sel = ['article','main','.job-detail','.job-description','.job-sec','#job-detail',
               '.position-detail','.job-info','.content'];
    for (var i=0;i<sel.length;i++){
      var e = document.querySelector(sel[i]);
      if (e && (e.innerText||'').length > 200) return e.innerText;
    }
    return document.body ? document.body.innerText : '';
  }

  function bridgeSend(payload){
    // 顶层导航不受混合内容限制;此处必须在用户激活仍有效时调用
    var win = window.open(INBOX, 'jobpilotCapture', 'width=680,height=820');
    if (!win) {
      alert('浏览器拦截了新窗口。\n请允许本站弹出窗口后重试,'
          + '\n或改用 JobPilot「数据连接 → 采集器」粘贴正文(无需书签)。');
      return;
    }
    var done = false;
    function deliver(){
      if (done) return;
      done = true;
      try {
        win.postMessage({
          __jobpilot_capture: 1,
          token: TOKEN,
          page_url: location.href,
          page_title: document.title || '',
          text: payload
        }, INBOX_ORIGIN);
      } catch (e) {
        alert('投递失败:' + e + '\n可改用「采集器」粘贴正文。');
      }
      window.removeEventListener('message', onMsg);
    }
    function onMsg(ev){
      var d = ev.data || {};
      if (d && d.__jobpilot_ready) deliver();
    }
    window.addEventListener('message', onMsg);
    // 桥页可能已先发出 ready(监听器还没挂上):主动 ping 让它重发
    setTimeout(function(){
      if (done) return;
      try { win.postMessage({ __jobpilot_ping: 1 }, INBOX_ORIGIN); } catch (e) {}
    }, 500);
    setTimeout(function(){
      if (done) return;
      window.removeEventListener('message', onMsg);
      alert('桥页没有响应。\n请改用 JobPilot「数据连接 → 采集器」粘贴正文。');
    }, 8000);
  }

  var txt = (pickText()||'')
      .replace(/[ \t\u3000]+/g,' ')
      .replace(/\n{3,}/g,'\n\n')
      .slice(0, 20000);
  if (txt.length < 20) {
    alert('页面正文太短。\n请在**岗位详情页**点击书签(城市列表页内容不完整)。');
    return;
  }

  // https 页面无法向 http 服务发 fetch(混合内容,连 127.0.0.1 也拦)→ 走桥页
  if (location.protocol === 'https:' && ENDPOINT.indexOf('http://') === 0) {
    bridgeSend(txt);
    return;
  }

  var ok = confirm('把当前页面可见内容交给 JobPilot?\n\n'
      + '服务地址: ' + ENDPOINT + '\n'
      + '站点: ' + location.hostname + '\n'
      + '只发送页面文字;不读取、不上传 Cookie、登录状态或浏览器存储。');
  if (!ok) return;
  fetch(ENDPOINT, {
    method: 'POST',
    headers: {'Content-Type': 'text/plain;charset=UTF-8'},
    credentials: 'omit',
    mode: 'cors',
    body: JSON.stringify({
      token: TOKEN,
      page_url: location.href,
      page_title: document.title || '',
      text: txt,
      attested: true
    })
  }).then(function(r){
    return r.text().then(function(t){
      var d; try { d = JSON.parse(t); } catch(e) { d = {message: t.slice(0,200)}; }
      return {status: r.status, data: d};
    });
  }).then(function(x){
    var d = (x.data && x.data.detail) ? x.data.detail : x.data;
    if (x.status === 200 && d && d.ok) {
      var line = [d.title, d.company_name, d.city, d.salary_display].filter(Boolean).join(' · ');
      alert('已采集到岗位库\n\n' + line + '\n来源: ' + (d.source_name||'') +
            (d.status === 'updated' ? '\n(该岗位已存在,已更新采集时间)' : '') +
            (d.matched_queued ? '\n已排队进行匹配' : '\n提示:还没有求职画像,匹配未触发'));
    } else if (x.status === 401) {
      alert('采集令牌无效(服务可能重装或令牌已重置)。\n'
        + '请回到 JobPilot「数据连接」页重新拖书签,或直接使用「采集器」。');
    } else {
      alert('采集失败 (' + x.status + '): ' + ((d && d.message) || JSON.stringify(d)));
    }
  }).catch(function(){
    alert('无法连接 JobPilot 服务:\n' + ENDPOINT + '\n请改用「采集器」粘贴页面文字。');
  });
})()"""


def bookmarklet_js(app_origin: str, token: str) -> str:
    """生成可拖到书签栏的采集书签。

    端点使用服务实际对外地址(不写死 127.0.0.1);模板内已带引号,
    这里只注入转义后的裸值,避免出现双重引号。
    """
    safe_token = str(token).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    endpoint = str(app_origin).rstrip("/") + "/api/v1/capture"
    safe_endpoint = endpoint.replace("\\", "\\\\").replace('"', '\\"')
    inbox = str(app_origin).rstrip("/") + "/capture-inbox"
    safe_inbox = inbox.replace("\\", "\\\\").replace('"', '\\"')
    safe_origin = str(app_origin).rstrip("/").replace("\\", "\\\\").replace('"', '\\"')
    return (_BOOKMARKLET_JS
            .replace("__TOKEN__", safe_token)
            .replace("__ENDPOINT__", safe_endpoint)
            .replace("__INBOX_ORIGIN__", safe_origin)
            .replace("__INBOX__", safe_inbox))
