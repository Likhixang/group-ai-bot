#!/usr/bin/env python3
"""/ip 共用工具：IP 校验、JSON 请求和有效评分归一化。"""

import json
import math
import urllib.request

TIMEOUT = 10


def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def num_score(value):
    """对齐 Egern：有限数字/数字字符串四舍五入到 0–100，缺失不补分。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return _round_half_up(max(0, min(100, number)))


def _fetch(url: str, *, user_agent=None):
    """GET 请求，返回 JSON object 或错误对象；可按源指定 User-Agent。"""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent if user_agent is not None else "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            payload = json.loads(resp.read().decode())
            return payload if isinstance(payload, dict) else {"_error": "unexpected JSON response"}
    except Exception as e:
        return {"_error": str(e)}


def is_valid_ip(ip: str) -> bool:
    """校验 IPv4 或 IPv6（用 stdlib 确保全覆盖）"""
    import ipaddress
    try:
        ipaddress.ip_address(ip.strip("[]"))
        return True
    except ValueError:
        return False
