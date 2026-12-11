"""采集限速与封禁记忆。

背景(2026-12-11 实测):无头浏览器 + 开发期反复测试,导致 BOSS 对出口 IP 返回
"访问受限…暂时被限制访问",持续约 2 小时。为避免重复触发:
- 命中风控/封锁信号时,把封锁状态持久化到 data/collect_block.json(含恢复时间);
- 恢复时间之前,拒绝再对该平台开启采集会话;
- 滚动间隔与轮数收紧(间隔 4.5s 起、轮数默认 2 上限 6);
- 这些是"少打扰",不是反检测:不做任何指纹伪装或绕过。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .. import config

_POLICY_PATH = config.DATA_DIR / "collect_block.json"

# 命中这些字样即视为平台封锁/风控(来自真实封锁页与接口返回)
BLOCK_TEXT_MARKERS = (
    "访问受限", "暂时被限制访问", "异常行为", "恢复正常", "您的环境存在异常",
    "访问频繁", "安全校验",
)

DEFAULT_BLOCK_SECONDS = 2 * 3600          # 平台未给恢复时间时的保守默认
SCROLL_DELAY_SECONDS = 4.5                # 每轮滚动最小间隔
DEFAULT_PAGES = 2
MAX_PAGES = 6


def _policy_file() -> Path:
    config.ensure_dirs()
    return _POLICY_PATH


def record_block(platform: str, reason: str, until_epoch: float | None = None) -> dict:
    """记录某平台的封锁状态(持久化,重启不丢)。"""
    until = until_epoch or (time.time() + DEFAULT_BLOCK_SECONDS)
    data = _read_all()
    data[platform] = {
        "reason": reason[:300],
        "until": until,
        "recorded_at": time.time(),
    }
    _policy_file().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data[platform]


def get_block(platform: str) -> dict | None:
    """返回仍生效的封锁状态;过期则清掉并返回 None。"""
    data = _read_all()
    entry = data.get(platform)
    if not entry:
        return None
    if time.time() >= entry.get("until", 0):
        data.pop(platform, None)
        try:
            _policy_file().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        return None
    return entry


def clear_block(platform: str) -> None:
    data = _read_all()
    if platform in data:
        data.pop(platform, None)
        _policy_file().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def remaining_seconds(platform: str) -> int:
    entry = get_block(platform)
    if not entry:
        return 0
    return max(0, int(entry["until"] - time.time()))


def _read_all() -> dict:
    p = _policy_file()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8")) or {}
    except (OSError, json.JSONDecodeError):
        return {}


def text_has_block_signal(text: str) -> bool:
    """页面文本或接口消息是否含封锁信号。"""
    t = text or ""
    return any(m in t for m in BLOCK_TEXT_MARKERS)
