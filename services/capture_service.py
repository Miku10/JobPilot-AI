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


def _guess_company(text: str, page_title: str) -> str:
    """公司信息块:优先标签后的值,其次公司名形态匹配,最后用页面标题兜底。"""
    m = re.search(r"(?:公司全称|企业名称|公司名称|单位)[:：]\s*([^\n]{2,40})", text or "")
    if m:
        return m.group(1).strip()
    m = re.search(r"公司信息\s*\n\s*([^\n]{2,40})", text or "")
    if m:
        cand = re.split(r"[·|]", m.group(1))[0].strip()
        if cand:
            return cand
    m = _COMPANY_RE.search(text or "")
    if m:
        return m.group(1).strip()
    pt = page_title or ""
    for sep in ("-", "|", "_", "·", "—"):
        if sep in pt:
            tail = pt.split(sep, 1)[1].strip()
            if 2 <= len(tail) <= 40 and not re.search(r"招聘|求职|人才|Job|职位", tail):
                return tail
    return ""


def extract_fields(text: str, page_title: str, page_url: str) -> dict:
    """从页面正文提取岗位字段(复用与手动导入相同的解析规则,不依赖站点私有 DOM)。"""
    parsed = job_service._parse_job_text(text or "")
    title = (parsed.get("title") or "").strip() or _guess_title(text, page_title)

    company = (parsed.get("company_name") or "").strip() or _guess_company(text, page_title)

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

    # 描述:优先取含岗位职责关键词的片段,否则取正文前段
    desc = text or ""
    idx = max(desc.find(h) for h in _TITLE_HINTS)
    if idx > 200:
        desc = desc[max(0, idx - 200):]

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


def capture_job(user_id: str, payload: dict) -> dict:
    """书签采集入口。payload: {token, page_url, page_title, text, attested}"""
    if not payload.get("attested"):
        raise ValueError("缺少用户确认(attested):需由用户主动点击书签采集当前页面")
    page_url = (payload.get("page_url") or "").strip()
    if not page_url:
        raise ValueError("缺少页面地址")
    try:
        page_url = sanitizer.validate_source_url(page_url)
    except ValueError as e:
        raise ValueError(f"POLICY_BLOCKED: {e}")

    raw_text = _clean_text(payload.get("text") or "")
    if len(raw_text) < 20:
        raise ValueError("页面正文过短,无法识别岗位信息(请在岗位详情页点击书签)")

    host = urlparse(page_url).hostname or ""
    source_code, source_name, norm_host = platform_for_host(host)
    conn = database.get_conn()
    src = conn.execute("SELECT id FROM sources WHERE code=?", (source_code,)).fetchone()
    if not src:
        raise ValueError(f"数据源 {source_code} 未初始化")
    source_id = src["id"]

    fields = extract_fields(raw_text, payload.get("page_title") or "", page_url)
    now = database.utcnow()
    dedupe = _dedupe(fields["company_name"], fields["title"], fields["city"],
                    fields["salary"].get("period") or "negotiable")

    with database.tx(immediate=True) as tx:
        dup = tx.execute("SELECT id, status, capture_channel FROM jobs WHERE dedupe_key=? AND status='active'",
                        (dedupe,)).fetchone()
        if dup:
            tx.execute("UPDATE jobs SET last_seen_at=?, last_verified_at=?, updated_at=?,"
                       " description_text=?, source_url=?, capture_channel='bookmarklet', capture_host=?"
                       " WHERE id=?",
                       (now, now, now, fields["description_text"], page_url, norm_host, dup["id"]))
            job_id, status = dup["id"], "updated"
        else:
            job_id = sanitizer.new_id()
            tx.execute(
                "INSERT INTO jobs (id, user_id, source_id, source_record_id, source_url, source_method,"
                " capture_channel, capture_host, title, company_name, career_track, category_code,"
                " location_json, salary_json, requirements_json, blue_collar_terms_json, description_text,"
                " published_at, first_seen_at, last_seen_at, last_verified_at, source_confidence,"
                " content_hash, dedupe_key, is_demo, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id, user_id, source_id, None, page_url, "manual_import",
                    "bookmarklet", norm_host,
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

    # 采集即匹配(与手动导入一致)
    profiles = [p["id"] for p in _profile_ids(user_id)]
    if profiles:
        from ..worker import runner
        runner.enqueue("job_match", {"career_profile_id": profiles[0], "user_id": user_id,
                                     "job_ids": [job_id]},
                       idempotency_key=f"jobmatch:{job_id}:{profiles[0]}")

    return {
        "ok": True,
        "job_id": job_id,
        "status": status,
        "title": fields["title"],
        "company_name": fields["company_name"],
        "city": fields["city"],
        "salary_display": fields["salary"].get("display"),
        "career_track": fields["career_track"],
        "source_name": source_name,
        "capture_host": norm_host,
        "authorization_basis": AUTH_BASIS,
        "matched_queued": bool(profiles),
        "note": ("已采集到本机岗位库;平台第三方工具许可待确认,仅用于个人求职辅助。"
                 if status == "captured" else "该岗位已存在,已更新采集时间与来源。"),
    }


def _dedupe(company: str, title: str, city: str | None, period: str) -> str:
    norm_company = re.sub(r"(有限公司|股份|集团|（.*?）|\(.*?\))", "", company or "").strip().lower()
    raw = f"{norm_company}|{(title or '').strip().lower()}|{city or ''}|{period}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _profile_ids(user_id: str) -> list[dict]:
    from . import profile_service
    return [{"id": p["id"]} for p in profile_service.list_profiles(user_id)]


def capture_history(user_id: str, limit: int = 20) -> list[dict]:
    rows = database.get_conn().execute(
        "SELECT j.id, j.title, j.company_name, j.source_url, j.capture_host, j.last_seen_at,"
        " s.name AS source_name FROM jobs j LEFT JOIN sources s ON s.id=j.source_id"
        " WHERE j.user_id=? AND j.capture_channel='bookmarklet' ORDER BY j.last_seen_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------- 书签生成
_BOOKMARKLET_JS = r"""javascript:(function(){
  var TOKEN = "__TOKEN__";
  var PORT = __PORT__;
  function pickText(){
    var sel = ['article','main','.job-detail','.job-description','.job-sec','#job-detail',
               '.position-detail','.job-info','.content'];
    for (var i=0;i<sel.length;i++){
      var e = document.querySelector(sel[i]);
      if (e && (e.innerText||'').length > 200) return e.innerText;
    }
    return document.body ? document.body.innerText : '';
  }
  var txt = (pickText()||'')
      .replace(/[ \t\u3000]+/g,' ')
      .replace(/\n{3,}/g,'\n\n')
      .slice(0, 20000);
  if (txt.length < 20) { alert('页面正文太短,请在岗位详情页点击本书签'); return; }
  var ok = confirm('把当前页面可见内容交给本机 JobPilot?\n\n'
      + '站点: ' + location.hostname + '\n'
      + '标题: ' + (document.title||'').slice(0,40) + '\n\n'
      + '只上传页面文字;不读取、不上传 Cookie、登录状态或浏览器存储。');
  if (!ok) return;
  var body = JSON.stringify({
    token: TOKEN,
    page_url: location.href,
    page_title: document.title || '',
    text: txt,
    attested: true
  });
  fetch('http://127.0.0.1:' + PORT + '/api/v1/capture', {
    method: 'POST',
    headers: {'Content-Type': 'text/plain;charset=UTF-8'},
    credentials: 'omit',
    body: body
  }).then(function(r){
    return r.text().then(function(t){
      var d; try { d = JSON.parse(t); } catch(e) { d = {message: t.slice(0,200)}; }
      return {status: r.status, data: d};
    });
  }).then(function(x){
    var d = (x.data && x.data.detail) ? x.data.detail : x.data;
    if (x.status === 200 && d && d.ok) {
      var line = [d.title, d.company_name, d.city, d.salary_display].filter(Boolean).join(' · ');
      alert('已采集到本机岗位库\n\n' + line + '\n来源: ' + (d.source_name||'') +
            (d.status === 'updated' ? '\n(该岗位已存在,已更新采集时间)' : '') +
            (d.matched_queued ? '\n已排队进行匹配' : '\n请先创建求职画像'));
    } else {
      alert('采集失败 (' + x.status + '): ' + ((d && d.message) || JSON.stringify(d)));
    }
  }).catch(function(e){
    alert('无法连接本机 JobPilot,请确认服务已启动:\n' + e);
  });
})()"""


def bookmarklet_js(app_port: int, token: str) -> str:
    """生成可拖到书签栏的采集书签。

    模板里已带引号,这里只注入转义后的裸值,避免出现双重引号。
    """
    safe_token = str(token).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return (_BOOKMARKLET_JS
            .replace("__TOKEN__", safe_token)
            .replace("__PORT__", str(int(app_port))))
