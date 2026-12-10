"""/ip 双源聚合与精简 Telegram HTML 报告，对齐 Egern IPCheck shared。"""

from concurrent.futures import ThreadPoolExecutor
from html import escape
import ipaddress
import math
from urllib.parse import quote

import ipcheck

SOURCE_IDS = ("ipbot", "ipx")
SOURCE_NAMES = {"ipbot": "ipbot.net", "ipx": "ipx.al"}
IPBOT_URL = "https://api.ipbot.net/api/ip/health?ip={ip}"
IPX_URL = "https://ipx.al/{ip}/json"


def _obj(value):
    return value if isinstance(value, dict) else {}


def _tri(value):
    return "命中" if value is True else "未命中" if value is False else "未知"


def _network(kind):
    return {"hosting": "机房 IP", "datacenter": "机房 IP", "residential": "住宅 IP",
            "mobile": "移动网络", "business": "企业网络", "isp": "ISP 网络"}.get(kind, kind or "类型未知")


def normalize(source: str, data: dict) -> dict:
    """将两个接口的核心字段归一化；不为缺失评分补值。"""
    rows = []
    if source == "ipbot":
        score = ipcheck.num_score(data.get("score"))
        location = [data.get("city") or data.get("region"), data.get("country")]
        org = data.get("isp")
        flags = _obj(data.get("flags"))
        kind = "住宅 IP" if flags.get("residential") is True else "移动网络" if flags.get("mobile") is True else "机房 IP" if flags.get("datacenter") is True else "类型未知"
        rows += [("网络类型", kind), ("健康状态", {"good": "良好", "moderate": "一般", "poor": "较差", "unknown": "未知"}.get(data.get("status") or "", "未知"))]
        rows += [(label, _tri(flags.get(key))) for key, label in
                 (("proxy", "代理"), ("vpn", "VPN"), ("tor", "Tor"), ("abuser", "滥用"), ("crawler", "爬虫"))]
    else:
        health = _obj(data.get("health"))
        loc = _obj(data.get("location"))
        score = ipcheck.num_score(health.get("score"))
        location = [loc.get("city"), loc.get("country")]
        org = data.get("org")
        native = _obj(data.get("native")).get("verdict")
        human = _obj(data.get("network")).get("humanPct")
        human_text = f"{human}%" if isinstance(human, (int, float)) and not isinstance(human, bool) and math.isfinite(human) and 0 <= human <= 100 else "未知"
        dnsbl = _obj(data.get("dnsbl"))
        lists = dnsbl.get("list")
        checked = [v for v in lists if isinstance(v, dict) and v.get("status") in ("listed", "clean")] if dnsbl.get("supported") is True and isinstance(lists, list) else []
        dnsbl_text = f"{sum(v['status'] == 'listed' for v in checked)}/{len(checked)} 命中" if checked else "未知"
        cov = _obj(health.get("coverage"))
        coverage = f"{cov['intel']}/{cov['intelTotal']}" if all(type(cov.get(k)) in (int, float) and math.isfinite(cov[k]) for k in ("intel", "intelTotal")) else "未知"
        rows += [("网络类型", _network(_obj(data.get("type")).get("verdict") or health.get("ipType"))),
                 ("原生性", "原生 IP" if native == "native" else native), ("ASN 人类流量", human_text),
                 ("健康等级", health.get("grade")), ("DNSBL", dnsbl_text),
                 ("RPKI", _obj(data.get("routing")).get("rpki")), ("情报覆盖", coverage)]
    asn = str(data.get("asn") or "").removeprefix("AS").removeprefix("as")
    network = " · ".join(str(v) for v in (f"AS{asn}" if asn else None, org) if v)
    return {"id": source, "name": SOURCE_NAMES[source], "ok": True, "score": score,
            "rows": [("位置", " ".join(str(v) for v in location if v)), ("网络", network), *rows]}


def _failed(source, error):
    return {"id": source, "name": SOURCE_NAMES[source], "ok": False,
            "score": None, "error": str(error), "rows": []}


def query_source(source: str, ip: str) -> dict:
    """查询单源，两源均按 Egern 校验响应 IP。"""
    try:
        url = IPBOT_URL if source == "ipbot" else IPX_URL
        data = ipcheck._fetch(url.format(ip=quote(ip, safe="")))
        if not isinstance(data, dict) or not data:
            raise ValueError("JSON 响应无效")
        if "_error" in data:
            return _failed(source, data["_error"])
        try:
            returned_ip = ipaddress.ip_address(data.get("ip", ""))
        except (ValueError, TypeError):
            raise ValueError("响应缺少有效 IP") from None
        if returned_ip != ipaddress.ip_address(ip):
            raise ValueError("返回 IP 不一致")
        return normalize(source, data)
    except Exception as exc:
        return _failed(source, exc)


def check_all(ip: str) -> dict:
    """并发查询固定双源，按 ipbot/ipx 排序，仅有效可用评分求均分。"""
    clean_ip = ip.strip("[]")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(query_source, source, clean_ip) for source in SOURCE_IDS]
        sources = [future.result() for future in futures]
    scores = [s["score"] for s in sources if s["ok"] and s["score"] is not None]
    overall = ipcheck._round_half_up(sum(scores) / len(scores)) if scores else None
    return {"ip": clean_ip, "sources": sources, "overall": overall, "score_count": len(scores)}


def _text_length(text):
    """以 UTF-16 单位计长，也覆盖 Telegram 的非 BMP emoji 长度。"""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def _esc(value, limit=96):
    """按转义后 UTF-16 长度限制字段，保留完整 HTML 实体。"""
    text = str(value) if value is not None and value != "" else "未知"
    out = []
    length = 0
    for char in text:
        encoded = escape(char)
        units = _text_length(encoded)
        if length + units > limit - 1:
            return "".join(out) + "…"
        out.append(encoded)
        length += units
    return "".join(out)


def format_report(result: dict) -> str:
    """只展示核心字段，双源分段有界，完整 HTML 总长严格小于 4096。"""
    parts = ["🛡 <b>IP 纯净度检测（双源）</b>", f"📍 <code>{_esc(result['ip'])}</code>"]
    overall = result["overall"]
    parts.append(f"📊 <b>参考均分: {overall}/100</b>（{result['score_count']} 源有效评分）" if overall is not None else "📊 <b>参考均分: 无评分</b>")
    for source in result["sources"]:
        parts += ["━━━━━━━━━━", f"<b>{source['name']}</b>"]
        if not source["ok"]:
            parts.append(f"⚠️ {source['name']} 查询失败: {_esc(source.get('error'))}")
            continue
        score = source["score"]
        block = [f"评分: {score}/100" if score is not None else "无评分"]
        # 对转义后的整行计预算，不切 HTML，也不让异常长字段挤掉其他源。
        for label, value in source["rows"]:
            line = f"{label}: {_esc(value)}"
            if _text_length("\n".join([*block, line])) > 1100:
                block.append("…")
                break
            block.append(line)
        parts.append("\n".join(block))
    parts += ["", "口径不同，仅供参考"]
    return "\n".join(parts)
