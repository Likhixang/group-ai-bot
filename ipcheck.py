"""IPQuery lookups and Telegram report formatting for /ip."""

import asyncio
import ipaddress
import json
import logging
import re
import subprocess
from html import escape
from pathlib import Path
from urllib.parse import urlencode

import httpx

API_URL = "https://api.ipqry.com"
SITE_URL = "https://ipqry.com"
TIMEOUT = 12
SCORER = Path(__file__).with_name("ipqry_score.cjs")
SIGNALS = {"proxy": "代理", "vpn": "VPN", "tor": "Tor", "hosting": "机房", "abuser": "滥用"}
logger = logging.getLogger(__name__)


def parse_ip(text: str) -> str:
    """Return a canonical IPv4/IPv6 address, without brackets or a scope ID."""
    if text.startswith("[") and text.endswith("]") and ":" in text:
        text = text[1:-1]
    if "%" in text:
        raise ValueError("unexpected IPv6 scope ID")
    return str(ipaddress.ip_address(text))


async def _fetch(client: httpx.AsyncClient, path: str, params: dict, ip: str, *, geo: bool) -> dict:
    try:
        response = await client.get(path, params=params)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        ok = data.get("status") == "success" if geo else data.get("ok") is True
        address = data.get("query" if geo else "ip")
        if not ok or not isinstance(address, str) or parse_ip(address) != ip:
            raise ValueError("unsuccessful lookup or unexpected IP")
        return data
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("IPQuery %s unavailable (%s)", "geo" if geo else "analysis", type(exc).__name__)
        return {}


async def _lookup_lists(client: httpx.AsyncClient, ip: str, asn) -> dict:
    params = {"ip": ip}
    if match := re.fullmatch(r"(?:AS)?([0-9]{1,10})", str(asn), re.IGNORECASE):
        params["asn"] = match[1]
    try:
        response = await client.get("/lists", params=params)
        response.raise_for_status()
        data = _object(response.json())
        if data.get("ok") is not True or not isinstance(data.get("hits"), list):
            raise ValueError("invalid blocklist report")
        return data
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("IPQuery lists unavailable (%s)", type(exc).__name__)
        return {}


def _score(report: dict, lists: dict) -> tuple[int, str] | None:
    try:
        result = subprocess.run(
            ["node", str(SCORER)], input=json.dumps({"report": report, "lists": lists}),
            text=True, capture_output=True, timeout=3, check=True,
        )
        data = _object(json.loads(result.stdout))
        score, grade = data.get("score"), data.get("grade")
        if type(score) is int and 0 <= score <= 100 and isinstance(grade, str) and re.fullmatch(r"(?:S|[A-F][+-]?)", grade):
            return score, grade
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.warning("IPQuery scorer unavailable (%s)", type(exc).__name__)
    return None


async def lookup_ip(ip: str) -> tuple[dict, dict, tuple[int, str] | None]:
    ip = parse_ip(ip)
    score = None
    async with httpx.AsyncClient(base_url=API_URL, timeout=TIMEOUT, headers={"Accept": "application/json"}) as client:
        geo, analysis = await asyncio.gather(
            _fetch(client, f"/geo/{ip}", {"lang": "zh-CN"}, ip, geo=True),
            _fetch(client, "/analysis", {"ip": ip}, ip, geo=False),
        )
        if analysis:
            lists = await _lookup_lists(client, ip, analysis.get("asn") or geo.get("asn"))
            if lists:
                score = await asyncio.to_thread(_score, analysis, lists)
    return geo, analysis, score


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return escape(" ".join(value.split())[:100]) if isinstance(value, str) else ""


def format_report(ip: str, geo: dict, analysis: dict, purity: tuple[int, str] | None = None) -> str:
    location = " · ".join(dict.fromkeys(filter(None, map(_text, (
        geo.get("country"), geo.get("regionName"), geo.get("city"),
    )))))
    asn = _text(geo.get("asn")) or _text(analysis.get("asn"))
    isp = _text(geo.get("isp")) or _text(geo.get("org"))
    network = " · ".join(filter(None, (f"AS{asn.removeprefix('AS')}" if asn else "", isp)))
    purity_text = f"<b>{purity[0]}/100</b> · {escape(purity[1])} 级" if purity else "暂不可用"
    lines = [f"<b>IP 纯净度查询</b> · <code>{escape(ip)}</code>", "",
             f"纯净度：{purity_text}", f"归属地：{location or '暂无数据'}", f"网络：{network or '暂无数据'}"]

    if analysis:
        flags = [
            _object(source.get("flags"))
            for source in _object(analysis.get("sources")).values()
            if isinstance(source, dict) and source.get("status") == "success"
        ]
        summaries = []
        for key, label in SIGNALS.items():
            votes = [value for flag in flags if isinstance(value := flag.get(key), bool)]
            # Count positive reports without hiding disagreement or treating missing data as clean.
            summaries.append(f"{label} {sum(votes)}/{len(votes)}" if votes else f"{label} 未知")
        lines.append("风险信号（命中 / 有结果）：\n" + " · ".join(summaries))

        dnsbl = analysis.get("dnsbl")
        statuses = [entry.get("status") for entry in dnsbl if isinstance(entry, dict)] if isinstance(dnsbl, list) else []
        listed, clean = statuses.count("listed"), statuses.count("clean")
        dnsbl_summary = f"命中 {listed} / 已检查 {listed + clean} 项" if listed or clean else "暂无数据"
        lines.append(f"DNS 黑名单：{dnsbl_summary}")
    else:
        lines.append("风险分析暂不可用。")

    link = escape(f"{SITE_URL}/iplookup/?{urlencode({'ip': ip})}", quote=True)
    lines.extend(("", f'来源：<a href="{link}">ipqry.com</a> · 结果仅供参考'))
    return "\n".join(lines)
