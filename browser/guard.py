"""浏览器动作守卫:验证页识别与自动暂停、频控退避、人类节奏。

合规边界(交付包 docs03 / 反不正当竞争法第 13 条):
- 不破解、不绕过、不调过验证码或风控;检测到验证页时**停止一切自动动作**,
  由用户在实时画面中自行完成验证;
- 降低自动化特征只用于避免"用户主动浏览"被误判,不用于规避访问限制;
- 同站导航有最小间隔,失败指数退避,不做批量抓取。
"""
from __future__ import annotations

import random
import re
import time

# 验证/风控页面特征(URL 或标题命中即视为需要人工介入)
_VERIFY_PATTERNS = (
    r"captcha", r"verify[-_]?(code|page)", r"verification", r"antibot", r"anti-bot",
    r"/check", r"punish", r"risk[-_]?control", r"slide[-_]?check",
    r"安全验证", r"人机验证", r"滑动验证", r"身份验证", r"访问验证", r"验证码校验", r"请完成验证",
)
_VERIFY_RE = re.compile("|".join(_VERIFY_PATTERNS), re.IGNORECASE)

# 站点级状态
_BLOCKED: dict[str, dict] = {}          # host -> {since, url, title}
_DISMISSED: dict[str, tuple] = {}       # host -> 用户已声明完成验证的 (url, title)
_LAST_NAV: dict[str, float] = {}        # host -> 上次导航时间
_FAIL_COUNT: dict[str, int] = {}        # host -> 连续失败次数

NAV_MIN_SECONDS = 3.0                    # 同站两次导航最小间隔
MAX_BACKOFF = 30.0                       # 失败退避上限


def host_of(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url or "")
    return (m.group(1) if m else "").lower()


def looks_like_verification(url: str, title: str) -> bool:
    return bool(_VERIFY_RE.search(url or "") or _VERIFY_RE.search(title or ""))


def block(host: str, url: str, title: str) -> dict:
    _BLOCKED[host] = {"since": time.time(), "url": url, "title": title}
    return _BLOCKED[host]


def resolve(host: str) -> None:
    """用户声明已完成人工验证:记录该验证页指纹,同一页面不再重复拦截。

    仅表示"用户自己完成了验证",系统不代填、不破解、不绕过。
    """
    info = _BLOCKED.pop(host, None)
    if info:
        _DISMISSED[host] = (info.get("url") or "", info.get("title") or "")
    _FAIL_COUNT[host] = 0


def blocked(host: str) -> dict | None:
    return _BLOCKED.get(host)


def check_page(host: str, url: str, title: str) -> bool:
    """返回是否需要暂停自动动作。

    - 已处于 blocked:继续暂停;
    - 命中验证特征但与用户已确认的那一页完全相同:放行(避免"我已完成验证"无效);
    - 命中新的验证特征:暂停。
    """
    if host in _BLOCKED:
        return True
    if not looks_like_verification(url, title):
        return False
    dismissed = _DISMISSED.get(host)
    if dismissed and dismissed == (url or "", title or ""):
        return False
    block(host, url, title)
    return True


def clear_dismissed(host: str) -> None:
    """站点导航变化后,旧的"已确认"指纹不再适用。"""
    _DISMISSED.pop(host, None)


def blocked_hosts() -> list[dict]:
    return [{"host": h, **v} for h, v in _BLOCKED.items()]


def nav_gate(host: str) -> tuple[bool, float]:
    """返回 (是否允许导航, 需等待秒数)。失败次数越多等待越久。"""
    fails = _FAIL_COUNT.get(host, 0)
    backoff = min(MAX_BACKOFF, NAV_MIN_SECONDS * (2 ** fails)) if fails else NAV_MIN_SECONDS
    elapsed = time.time() - _LAST_NAV.get(host, 0)
    wait = max(0.0, backoff - elapsed)
    return (wait <= 0.0), wait


def note_nav(host: str) -> None:
    _LAST_NAV[host] = time.time()


def note_failure(host: str) -> None:
    _FAIL_COUNT[host] = _FAIL_COUNT.get(host, 0) + 1


def note_success(host: str) -> None:
    _FAIL_COUNT[host] = 0


async def human_pause(min_ms: int = 140, max_ms: int = 420) -> float:
    """动作前后加入人类尺度的停顿,避免零间隔机器节奏。"""
    import asyncio
    d = random.uniform(min_ms, max_ms) / 1000
    await asyncio.sleep(d)
    return round(d * 1000)


async def current_page_info(cdp, session_id: str) -> tuple[str, str]:
    """读取当前 URL 与标题(固定模板,不执行外部输入)。"""
    try:
        r = await cdp.send("Runtime.evaluate",
                           {"expression": "JSON.stringify([location.href, document.title||''])",
                            "returnByValue": True},
                           session_id=session_id, timeout=6)
        import json
        arr = json.loads(r.get("result", {}).get("value") or "[]")
        return (arr[0] or "", arr[1] or "") if len(arr) == 2 else ("", "")
    except Exception:
        return "", ""
