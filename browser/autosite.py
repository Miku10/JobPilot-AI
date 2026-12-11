"""自动采集编排:程序负责搜索与翻页,登录与验证码仍由人完成。

为什么关键词走 URL 而不是模拟输入+回车:
实测 BOSS  geek 搜索框回车是"选中下拉建议",不是提交搜索
(点击输入框成功、insertText 成功、Enter 返回 200,但 URL 不变)。
而 /web/geek/job?query=X&city=Y 正是用户自己搜索后得到的地址,
用它更可靠,也不涉及构造站内接口请求。

为什么"翻页"用滚动:实测 BOSS 无分页控件(8 种分页选择器全部未命中),
列表是无限滚动,滚动才会触发下一页接口。
"""
from __future__ import annotations

import asyncio
import re

# 平台配置:仅页面地址与只读探测选择器,不含任何接口调用
PLATFORM_CONFIG = {
    "boss": {
        "label": "BOSS直聘",
        "home": "https://www.zhipin.com/web/geek/job",
        "search_url": lambda kw, city_code, page: (
            f"https://www.zhipin.com/web/geek/job?query={kw}"
            + (f"&city={city_code}" if city_code else "")
            + (f"&page={page}" if page > 1 else "")
        ),
        # 实测命中的选择器
        "search_input": [".search-input-box input", "input[placeholder*='搜索']"],
        "cards": ["[class*=job-card]"],
        "login_markers": ["[ka=header-login]", ".login-register"],
        "scroll": True,
    },
    "zhaopin": {
        "label": "智联招聘",
        "home": "https://sou.zhaopin.com/",
        "search_url": lambda kw, city_code, page: (
            "https://sou.zhaopin.com/?kw=" + kw
            + (f"&jl={city_code}" if city_code else "")
        ),
        "search_input": ["input[name='query']", "#searchInput", "input[placeholder*='搜索']"],
        "cards": ["a.jobinfo--title", "[class*=job-card]", ".positionlist--wrapper"],
        "login_markers": [".login-dialog", "#loginBox"],
        "scroll": True,
    },
    "yupao": {
        "label": "鱼泡直聘",
        "home": "https://www.yupao.com/",
        "search_url": lambda kw, city_code, page: (
            "https://www.yupao.com/so/" + kw + (f"-{city_code}" if city_code else "")
        ),
        "search_input": ["input[placeholder*='搜索']", "input[name='keyword']"],
        "cards": ["[class*=job-card]", "[class*=work-item]"],
        "login_markers": [".login-box", "#login"],
        "scroll": True,
    },
}

# BOSS 常用城市码(仅内置常见几个;缺失时不猜,直接让用户在页面里选好城市再采集)
CITY_CODES = {
    "北京": "101010100", "上海": "101020100", "广州": "101280100", "深圳": "101280600",
    "杭州": "101210100", "成都": "101270100", "武汉": "101200100", "南京": "101190100",
    "苏州": "101190400", "西安": "101110100", "重庆": "101040100", "东莞": "101281600",
    "佛山": "101280800", "长沙": "101250100", "郑州": "101180100", "天津": "101030100",
    "合肥": "101220100", "青岛": "101120200", "济南": "101120100", "宁波": "101210400",
}


def resolve_city(city: str | None) -> str | None:
    if not city:
        return None
    key = city.strip().rstrip("市")
    return CITY_CODES.get(key)


def build_url(platform: str, keyword: str, city: str | None, page: int) -> str:
    cfg = PLATFORM_CONFIG[platform]
    code = resolve_city(city)
    if page > 1 and platform == "boss" and not code:
        raise ValueError("翻页需要城市码;请先在镜像里选好城市后手动采集,或用内置城市")
    return cfg["search_url"](keyword.strip()[:60], code, page)
