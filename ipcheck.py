#!/usr/bin/env python3
"""
IP 纯净度检测核心模块
基于 https://ip.net.coffee/ 提供的数据源进行查询与评估：
- 主查询: /api/iprisk/{ip}
- 增强接口: /api/ipv2/radar/{asn}、/api/ipv2/dnsbl/{ip}、/api/ipv2/heat/{ip}、/api/ipv2/bgp/{ip}
"""

from concurrent.futures import ThreadPoolExecutor
import html as html_mod
import json
import math
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://ip.net.coffee/api/iprisk/{ip}"
RADAR_URL = "https://ip.net.coffee/api/ipv2/radar/{asn}"
DNSBL_URL = "https://ip.net.coffee/api/ipv2/dnsbl/{ip}"
HEAT_URL = "https://ip.net.coffee/api/ipv2/heat/{ip}"
BGP_URL = "https://ip.net.coffee/api/ipv2/bgp/{ip}"
TIMEOUT = 10

# 台湾地区码归一到 CN，保持与一个中国原则一致
_CN_REGIONS = {"TW"}

# Spamhaus PBL 属于家宽/动态段策略提示，不代表恶意，按纯净计
_SPAMHAUS_PBL_CODES = {"127.0.0.10", "127.0.0.11"}

# 场景评估地区限制表（对齐 Net.Coffee /ip/ip-page-v2.js）
_SCENE_REGION = {
    "tiktok": {
        "block": {"CN", "HK", "IN", "IR", "AF", "KP", "JO", "SO", "SN", "KG", "UZ"},
        "partial": set(),
    },
    "social": {
        "block": {"CN", "IR", "KP", "TM"},
        "partial": {"RU", "MM"},
    },
    "ai": {
        "block": {"CN", "RU", "BY", "IR", "KP", "CU", "SY", "AF"},
        "partial": {"HK", "MO", "VE", "MM"},
    },
}


def _cn_norm_cc(cc: str) -> str:
    """把港澳台地区码归一到 CN"""
    if not cc:
        return cc
    c = cc.upper()
    return "CN" if c in _CN_REGIONS else c


def _flag(cc: str) -> str:
    """国家代码转国旗 emoji，如 JP → 🇯🇵（港澳台归一到 CN）"""
    if not cc or len(cc) != 2:
        return ""
    cc = _cn_norm_cc(cc)
    try:
        return chr(ord(cc[0].upper()) + 0x1F1E6 - 0x41) + chr(ord(cc[1].upper()) + 0x1F1E6 - 0x41)
    except Exception:
        return ""


def _score_color(score: int | None) -> str:
    if score is None:
        return "ℹ️"
    if score >= 85:
        return "🟢"
    elif score >= 70:
        return "🟡"
    elif score >= 55:
        return "🟠"
    elif score >= 40:
        return "🔴"
    else:
        return "❌"


def _risk_label(score: int | None) -> str:
    if score is None:
        return "无评分"
    if score >= 85:
        return "高纯净"
    elif score >= 70:
        return "可用"
    elif score >= 55:
        return "有风险"
    elif score >= 40:
        return "严重污染"
    elif score >= 20:
        return "黑名单"
    else:
        return "高危"


def _is_valid_asn(asn_val) -> bool:
    """ASN 有效检测：过滤 AS0/ASNone/空 等占位值"""
    if not asn_val or not isinstance(asn_val, str):
        return False
    s = asn_val.strip()
    if not s or s.upper() in ("AS0", "ASNONE", "AS?", "NONE", "NULL", ""):
        return False
    return True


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


def _leading_float(val):
    """从 '0.0555 (High)' 这类字符串中提取前导数字；无法解析返回 None"""
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.match(r"^\s*([0-9]*\.?[0-9]+)", str(val))
    return float(m.group(1)) if m else None


def _compute_scene_scores(result: dict):
    """按 Net.Coffee 官方规则计算 TikTok / 社媒运营 / AI 应用 场景评分（0-10）"""
    ip = result.get("ip", "")
    if ":" in ip or result.get("is_public_service") or result.get("is_bogon"):
        return None

    score = result.get("score")
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        return None

    base = _round_half_up(float(score) / 10.0)
    loc = result.get("location") or {}
    cc = str(loc.get("country_code") or "").upper()
    reg = str(result.get("registered_country_code") or "").upper()
    company_type = str(result.get("company_type") or "").lower()
    asn_kind = str(result.get("asn_kind") or "").lower()

    dc = bool(result.get("is_datacenter") or company_type == "hosting" or asn_kind in ("hosting", "cdn"))
    native = bool(cc and reg and cc == reg)
    broadcast = bool(cc and reg and cc != reg)
    human = not dc and not result.get("is_crawler") and not result.get("is_public_service")
    business = company_type == "business"
    pv = bool(result.get("is_proxy") or result.get("is_vpn") or result.get("is_tor"))

    intel = result.get("intelligence") or {}
    threats = bool(result.get("is_abuser"))

    ab_raw = _leading_float(
        intel.get("abuser_score_raw") if intel.get("abuser_score_raw") is not None else result.get("abuser_score")
    )
    if ab_raw is not None:
        if ab_raw > 0.05:
            ab_pen = 2.0
        elif ab_raw > 0.025:
            ab_pen = 1.0
        elif ab_raw > 0.01:
            ab_pen = 0.5
        else:
            ab_pen = 0.0
    else:
        lv = str(intel.get("abuser_level") or "").lower()
        ab_pen = 2.0 if lv in ("high", "very_high", "veryhigh") else (1.0 if lv == "elevated" else 0.0)

    hp_raw = intel.get("rep_threat")
    if hp_raw in (None, ""):
        hp_raw = intel.get("httpbl_threat")
    hp_val = _leading_float(hp_raw)
    hp_pen = 0.0
    if hp_val is not None and hp_val > 0:
        hp_pen = 1.0 if hp_val <= 25 else 2.0

    crawler = bool(result.get("is_crawler"))
    risky = threats or ab_pen > 0 or hp_pen > 0 or crawler or pv

    def calc(kind: str) -> dict:
        s = float(base)
        if native:
            s += 0.5
        if human:
            s += 0.5
        if business:
            s -= 0.5
        if dc:
            s -= 2.0
        if broadcast:
            s -= 1.0
        if kind != "ai" and dc:
            s -= 1.0
        if pv:
            s -= 2.0 if kind == "ai" else 3.0
        if threats:
            s -= 0.5 if kind == "ai" else 1.0
        s -= ab_pen
        s -= hp_pen
        if crawler:
            s -= 0.5

        si = max(0, min(10, _round_half_up(s)))
        if risky and si > 9:
            si = 9

        rule = _SCENE_REGION[kind]
        if cc in rule["block"]:
            return {"score": 0, "blocked": True, "verdict": "地区不可用"}
        partial = cc in rule["partial"]
        if partial and si > 5:
            si = 5

        if partial:
            verdict = "部分可用"
        elif si >= 10:
            verdict = "极佳"
        elif si >= 8:
            verdict = "推荐"
        elif si >= 5:
            verdict = "可以尝试" if kind == "ai" else "可用"
        else:
            verdict = "不推荐"

        return {"score": si, "blocked": False, "verdict": verdict}

    return {
        "tiktok": calc("tiktok"),
        "social": calc("social"),
        "ai": calc("ai"),
    }


def _parse_radar(raw, result: dict):
    """解析 Cloudflare Radar 人机流量比例，并按本 IP 风险信号修正"""
    if not isinstance(raw, dict) or raw.get("ok") is not True:
        return None
    human_raw = raw.get("human")
    if isinstance(human_raw, bool) or not isinstance(human_raw, (int, float)):
        return None

    h = float(human_raw)
    if result.get("is_tor"):
        h *= 0.4
    elif result.get("is_proxy") or result.get("is_vpn"):
        h *= 0.6
    if result.get("is_crawler"):
        h = min(h, h * 0.3 + 2.0)
    if result.get("is_abuser"):
        h -= 5.0
    h = round(max(1.0, min(99.0, h)), 1)

    return {
        "raw_human": round(float(human_raw), 1),
        "human": h,
        "bot": round(100.0 - h, 1),
        "range": str(raw.get("range") or "28d"),
    }


def _parse_dnsbl(raw):
    """解析 12 家 DNSBL 查询结果，过滤 Spamhaus PBL 家宽策略误报"""
    if not isinstance(raw, dict) or raw.get("supported") is not True:
        return None
    items = raw.get("results")
    if not isinstance(items, list) or not items:
        return None

    total = 0
    clean = 0
    timeout_cnt = 0
    pbl_filtered = 0
    listed = []

    for item in items:
        if not isinstance(item, dict):
            continue
        engine = str(item.get("engine") or item.get("zone") or "").strip()
        zone = str(item.get("zone") or "")
        codes = [str(c) for c in (item.get("codes") or []) if c]
        is_listed = bool(item.get("listed"))
        status = str(item.get("status") or "")

        if is_listed and "spamhaus" in zone.lower():
            real_codes = [c for c in codes if c not in _SPAMHAUS_PBL_CODES]
            if not real_codes:
                is_listed = False
                pbl_filtered += 1
            else:
                codes = real_codes

        total += 1
        if is_listed:
            listed.append({"engine": engine, "codes": codes})
        elif status == "timeout":
            timeout_cnt += 1
        else:
            clean += 1

    if total == 0:
        return None

    return {
        "total": total,
        "clean": clean,
        "listed": listed,
        "timeout": timeout_cnt,
        "pbl_filtered": pbl_filtered,
    }


def _parse_heat(raw):
    """解析 C 段（/24）近 14 天热度趋势"""
    if not isinstance(raw, dict) or raw.get("supported") is not True:
        return None
    idx = raw.get("idx")
    if isinstance(idx, bool) or not isinstance(idx, (int, float)):
        return None
    chg = raw.get("chg")
    return {
        "base": str(raw.get("base") or ""),
        "idx": int(idx),
        "mode": str(raw.get("mode") or ""),
        "chg": int(chg) if isinstance(chg, (int, float)) and not isinstance(chg, bool) else 0,
    }


def _parse_bgp(raw):
    """解析 BGP 路由观测，取占比最高的上游"""
    if not isinstance(raw, dict):
        return None
    ups = raw.get("upstreams")
    if not isinstance(ups, list) or not ups:
        return None

    parsed = []
    for u in ups[:3]:
        if not isinstance(u, dict) or not u.get("asn"):
            continue
        share = u.get("share")
        parsed.append({
            "asn": u.get("asn"),
            "name": str(u.get("name") or ""),
            "share": round(float(share), 1) if isinstance(share, (int, float)) else 0.0,
            "tier1": bool(u.get("tier1")),
        })
    if not parsed:
        return None

    paths = raw.get("paths")
    return {
        "prefix": str(raw.get("prefix") or ""),
        "paths": int(paths) if isinstance(paths, (int, float)) and not isinstance(paths, bool) else 0,
        "upstreams": parsed,
    }


def _fetch(url: str):
    """GET 请求，返回 JSON object 或错误对象。"""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            payload = json.loads(resp.read().decode())
            return payload if isinstance(payload, dict) else {"_error": "unexpected JSON response"}
    except Exception as e:
        return {"_error": str(e)}


def check_ip(ip: str) -> dict:
    """
    通过 ip.net.coffee 检测指定 IP（主查询 + v2 增强接口），返回结构化结果。
    """
    clean_ip = ip.strip("[]")
    encoded_ip = urllib.parse.quote(clean_ip, safe="")
    result = {
        "ip": clean_ip,
        "score": None,
        "risk_level": "无评分",
        "is_proxy": False,
        "is_vpn": False,
        "is_tor": False,
        "is_datacenter": False,
        "is_abuser": False,
        "is_crawler": False,
        "is_mobile": False,
        "is_residential": False,
        "is_public_service": False,
        "is_bogon": False,
        "location": {},
        "registered_country": "",
        "registered_country_code": "",
        "native_status": "",
        "isp": "",
        "company_type": "",
        "company_name": "",
        "datacenter_name": "",
        "asn": "",
        "asn_num": None,
        "asn_org": "",
        "asn_kind": "",
        "asn_tbps": "",
        "asn_ipv4_count": None,
        "cidr": "",
        "rdns": "",
        "rpki_status": "",
        "reddit_blocked": False,
        "public_service": None,
        "intelligence": {},
        "abuser_score": "",
        "vpn_trace": None,
        "geo_sources": [],
        "dc_neighbors_count": 0,
        "related_domains": [],
        "tags": [],
        "ai_verdict": None,
        "radar": None,
        "dnsbl": None,
        "heat": None,
        "bgp": None,
        "scene_scores": None,
        "error": None,
        "sources": {},
    }

    url = API_URL.format(ip=encoded_ip)
    raw_data = _fetch(url)
    data = raw_data if isinstance(raw_data, dict) else {}
    result["sources"]["ip.net.coffee"] = data if "_error" not in data else {}

    if "_error" in data or not data:
        result["error"] = data.get("_error") or "unknown error"
        return result

    # 信任评分
    score = num_score(data.get("trust_score"))
    result["score"] = score
    result["risk_level"] = _risk_label(score)

    # 风险与网络属性
    result["is_datacenter"] = bool(data.get("is_datacenter", False))
    result["is_residential"] = bool(data.get("isResidential", False))
    result["is_vpn"] = bool(data.get("is_vpn", False))
    result["is_proxy"] = bool(data.get("is_proxy", False))
    result["is_tor"] = bool(data.get("is_tor", False))
    result["is_crawler"] = bool(data.get("is_crawler", False))
    result["is_abuser"] = bool(data.get("is_abuser", False))
    result["is_mobile"] = bool(data.get("is_mobile", False))
    result["is_public_service"] = bool(data.get("is_public_service", False))
    result["is_bogon"] = bool(data.get("is_bogon", False))

    # 位置信息
    country = data.get("country", "") or ""
    country_code = data.get("countryCode", "") or ""
    city = data.get("city", "") or ""
    state = data.get("region", "") or ""
    result["location"] = {
        "country": country,
        "country_code": country_code,
        "city": city,
        "state": state,
    }

    # 原生性：注册地与归属地比对
    reg_country = data.get("registered_country", "") or ""
    reg_cc = data.get("registered_country_code", "") or ""
    result["registered_country"] = reg_country
    result["registered_country_code"] = reg_cc
    if not result["is_public_service"] and not result["is_bogon"] and country_code and reg_cc:
        result["native_status"] = "native" if country_code.upper() == reg_cc.upper() else "broadcast"

    # ISP / 组织 / 路由
    isp = data.get("isp", "") or data.get("company_name", "") or ""
    result["isp"] = isp
    result["company_type"] = data.get("company_type", "") or ""
    result["company_name"] = data.get("company_name", "") or ""
    result["datacenter_name"] = data.get("datacenter_name", "") or ""
    result["abuser_score"] = data.get("abuser_score", "") or ""
    result["cidr"] = data.get("cidr", "") or ""
    result["rdns"] = data.get("rdns", "") or ""
    result["rpki_status"] = data.get("rpki_status", "") or ""
    result["reddit_blocked"] = bool(data.get("reddit_blocked", False))

    # ASN 详情
    asn_num = data.get("asn")
    as_org = data.get("asOrganization", "") or data.get("asname", "") or ""
    result["asn_num"] = asn_num
    result["asn_org"] = as_org
    result["asn_kind"] = data.get("asn_kind", "") or ""
    result["asn_tbps"] = data.get("asn_tbps", "") or ""
    result["asn_ipv4_count"] = data.get("asn_ipv4_count")
    if asn_num:
        result["asn"] = f"AS{asn_num} {as_org}".strip()
    elif as_org:
        result["asn"] = as_org

    # 公共服务
    if data.get("is_public_service") and isinstance(data.get("public_service"), dict):
        result["public_service"] = data["public_service"]

    # 威胁与情报
    intel = data.get("intelligence")
    if isinstance(intel, dict):
        result["intelligence"] = intel

    # VPN 溯源 / 多源地理 / 同机房邻居
    if isinstance(data.get("vpn_trace"), dict):
        result["vpn_trace"] = data["vpn_trace"]
    if isinstance(data.get("geo_sources"), list):
        result["geo_sources"] = [g for g in data["geo_sources"] if isinstance(g, dict)]
    if isinstance(data.get("dc_neighbors"), list):
        result["dc_neighbors_count"] = len(data["dc_neighbors"])

    # 关联域名（取前 5 个）
    rel = data.get("related_domains")
    if isinstance(rel, list):
        result["related_domains"] = [
            d.get("domain") for d in rel if isinstance(d, dict) and d.get("domain")
        ][:5]

    # AI / 场景分析
    ai_verdict = data.get("ai_verdict")
    if isinstance(ai_verdict, dict):
        result["ai_verdict"] = ai_verdict

    # 并发拉取 /api/ipv2/* 增强数据（跳过 bogon 与公共服务）
    if not result["is_bogon"] and not result["is_public_service"]:
        is_v6 = ":" in clean_ip
        tasks = {"bgp": BGP_URL.format(ip=encoded_ip)}
        if asn_num is not None and str(asn_num).isdigit() and int(asn_num) > 0:
            tasks["radar"] = RADAR_URL.format(asn=asn_num)
        if not is_v6:
            tasks["dnsbl"] = DNSBL_URL.format(ip=encoded_ip)
            tasks["heat"] = HEAT_URL.format(ip=encoded_ip)

        v2_raw = {}
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            futures = {name: pool.submit(_fetch, target) for name, target in tasks.items()}
            for name, future in futures.items():
                try:
                    v2_raw[name] = future.result()
                except Exception:
                    v2_raw[name] = None

        if "radar" in v2_raw:
            result["radar"] = _parse_radar(v2_raw["radar"], result)
        if "dnsbl" in v2_raw:
            result["dnsbl"] = _parse_dnsbl(v2_raw["dnsbl"])
        if "heat" in v2_raw:
            result["heat"] = _parse_heat(v2_raw["heat"])
        if "bgp" in v2_raw:
            result["bgp"] = _parse_bgp(v2_raw["bgp"])

    # 适用场景评分（仅 IPv4 且非公共服务）
    result["scene_scores"] = _compute_scene_scores(result)

    # 标签
    tags = []
    if result["native_status"] == "native":
        tags.append("原生 IP")
    elif result["native_status"] == "broadcast":
        tags.append("广播 IP")
    if result["is_residential"]:
        tags.append("原生住宅")
    if result["is_datacenter"]:
        tags.append("数据中心/机房")
    if result["is_mobile"]:
        tags.append("移动网络")
    if result["is_vpn"]:
        tags.append("VPN")
    if result["is_proxy"]:
        tags.append("代理")
    if result["is_tor"]:
        tags.append("Tor出口")
    if result["is_crawler"]:
        tags.append("爬虫")
    if result["is_abuser"]:
        tags.append("已知滥用")

    if ai_verdict and isinstance(ai_verdict, dict) and ai_verdict.get("label"):
        lbl = ai_verdict["label"]
        if lbl not in tags and lbl not in ("IDC", "Non-routable"):
            tags.append(lbl)

    result["tags"] = tags
    return result


def format_report(result: dict, header: bool = True) -> str:
    """格式化为 Telegram HTML 报告

    header=False 时省略标题、IP 行与数据源脚注，供三源报告拼接使用。
    """
    ip = result["ip"]
    score = result["score"]
    color = _score_color(score)
    risk = result["risk_level"]
    tags = result.get("tags", [])
    loc = result.get("location", {})

    def esc(t):
        return html_mod.escape(str(t or ""))

    lines = []
    if header:
        lines.append("🛡 <b>IP 纯净度检测</b>")
        lines.append(f"📍 <code>{esc(ip)}</code>")
        lines.append("")
    if result.get("error"):
        lines.append(f"⚠️ Net.Coffee 查询失败: {esc(result['error'])}")
        return "\n".join(lines)
    score_text = f"评分: {score}/100" if score is not None else "无评分"
    lines.append(f"{color} <b>{score_text}</b> — {risk}")
    lines.append("")

    parts = []
    if loc.get("city"):
        parts.append(esc(loc["city"]))
    if loc.get("state") and loc.get("state") != loc.get("city"):
        parts.append(esc(loc["state"]))
    if loc.get("country"):
        parts.append(esc(loc["country"]))

    main_cc = loc.get("country_code", "")
    if parts:
        main_flag = _flag(main_cc) if main_cc else ""
        loc_line = f"🌍 <b>位置:</b> {' '.join(p for p in [main_flag, *parts] if p)}"
        native_status = result.get("native_status")
        if native_status == "native":
            loc_line += "（原生 IP）"
        elif native_status == "broadcast":
            reg_cc = (result.get("registered_country_code") or "").upper()
            reg_flag = _flag(reg_cc)
            reg_txt = " ".join(x for x in [reg_flag, esc(reg_cc)] if x)
            loc_line += f"（广播 IP · 注册于 {reg_txt}）" if reg_txt else "（广播 IP）"
        lines.append(loc_line)

    if result.get("isp"):
        isp_line = f"🏢 <b>ISP:</b> {esc(result['isp'])}"
        dc_name = result.get("datacenter_name") or ""
        if dc_name and dc_name.lower() not in result["isp"].lower():
            isp_line += f" ({esc(dc_name)})"
        lines.append(isp_line)

    asn = result.get("asn", "")
    if asn and _is_valid_asn(asn):
        asn_str = esc(asn)
        asn_extra = []
        if result.get("asn_tbps"):
            asn_extra.append(esc(result["asn_tbps"]))
        if result.get("asn_ipv4_count"):
            cnt = result["asn_ipv4_count"]
            if cnt >= 10000:
                cnt_str = f"{cnt // 10000}万 IP"
            else:
                cnt_str = f"{cnt} IP"
            asn_extra.append(cnt_str)
        if asn_extra:
            asn_str += f" ({' · '.join(asn_extra)})"
        lines.append(f"🔗 <b>ASN:</b> {asn_str}")
    elif asn:
        lines.append(f"🔗 <b>ASN:</b> {esc(asn)}")
    else:
        lines.append("🔗 <b>ASN:</b> 未知")

    # CIDR & RPKI 状态
    cidr_parts = []
    if result.get("cidr"):
        cidr_parts.append(esc(result["cidr"]))
    if result.get("rpki_status"):
        rpki_map = {"valid": "RPKI 有效", "invalid": "RPKI 无效", "not_found": "RPKI 未宣告"}
        rpki_text = rpki_map.get(result["rpki_status"].lower(), f"RPKI {result['rpki_status']}")
        cidr_parts.append(esc(rpki_text))
    if cidr_parts:
        lines.append(f"🛣 <b>路由:</b> {' · '.join(cidr_parts)}")

    # BGP 上游
    bgp = result.get("bgp")
    if bgp and isinstance(bgp, dict) and bgp.get("upstreams"):
        up_parts = []
        for u in bgp["upstreams"][:3]:
            t1 = "[T1]" if u.get("tier1") else ""
            up_parts.append(f"AS{esc(u['asn'])}{t1} {u['share']}%")
        lines.append(f"🔀 <b>BGP 上游:</b> {' · '.join(up_parts)}")

    if result.get("rdns"):
        lines.append(f"🌐 <b>rDNS:</b> {esc(result['rdns'])}")

    # 公共服务
    pub = result.get("public_service")
    if pub and isinstance(pub, dict) and pub.get("service"):
        pub_desc = esc(pub["service"])
        if pub.get("note"):
            pub_desc += f" ({esc(pub['note'])})"
        lines.append(f"🏛 <b>公共服务:</b> {pub_desc}")

    if tags:
        lines += ["", f"🏷 <b>标记:</b> {' · '.join(esc(t) for t in tags)}"]

    lines += ["", "<b>检测项:</b>"]
    check_items = [
        ("数据中心", result.get("is_datacenter", False)),
        ("原生住宅", result.get("is_residential", False)),
        ("VPN", result.get("is_vpn", False)),
        ("代理", result.get("is_proxy", False)),
        ("Tor出口", result.get("is_tor", False)),
        ("已知滥用", result.get("is_abuser", False)),
    ]

    for name, is_flagged in check_items:
        if name == "原生住宅":
            icon = "✅" if is_flagged else "ℹ️"
            val = "是" if is_flagged else "否"
        else:
            icon = "❌" if is_flagged else "✅"
            val = "是" if is_flagged else "否"
        lines.append(f"{icon} {name}: {val}")

    # 增强维度：人机流量 / C段热度 / 场景评估 / DNSBL
    extra_lines = []

    radar = result.get("radar")
    if radar and isinstance(radar, dict):
        extra_lines.append(
            f"🤖 <b>人机流量 ({esc(radar.get('range', '28d'))}):</b> "
            f"人类 {radar['human']}% · 机器 {radar['bot']}%"
        )

    heat = result.get("heat")
    if heat and isinstance(heat, dict):
        chg = heat.get("chg", 0)
        chg_str = f"{chg:+d}%" if chg else "0%"
        mode_txt = f"{esc(heat['mode'])} · " if heat.get("mode") else ""
        extra_lines.append(
            f"🔥 <b>C段热度 (/24):</b> 指数 {heat['idx']}/100（{mode_txt}近 7 天 {chg_str}）"
        )

    scenes = result.get("scene_scores")
    if scenes and isinstance(scenes, dict):
        scene_parts = []
        for key, label in (("tiktok", "TikTok"), ("social", "社媒"), ("ai", "AI")):
            sc = scenes.get(key)
            if not sc:
                continue
            if sc.get("blocked"):
                scene_parts.append(f"{label} 🚫{esc(sc['verdict'])}")
            else:
                scene_parts.append(f"{label} {sc['score']}/10({esc(sc['verdict'])})")
        if scene_parts:
            extra_lines.append(f"🎯 <b>场景评估:</b> {' · '.join(scene_parts)}")

    dnsbl = result.get("dnsbl")
    if dnsbl and isinstance(dnsbl, dict):
        listed = dnsbl.get("listed") or []
        total = dnsbl.get("total", 0)
        clean = dnsbl.get("clean", 0)
        pbl = dnsbl.get("pbl_filtered", 0)
        if listed:
            engs = ", ".join(esc(x["engine"]) for x in listed[:5])
            extra_lines.append(f"🛡 <b>DNSBL 黑名单:</b> ❌ 命中 {len(listed)}/{total}（{engs}）")
        else:
            pbl_note = f"（忽略 {pbl} 项 PBL）" if pbl else ""
            extra_lines.append(f"🛡 <b>DNSBL 黑名单:</b> ✅ {clean}/{total} 全部纯净{pbl_note}")

    if extra_lines:
        lines += ["", *extra_lines]

    # 社区与威胁情报
    intel = result.get("intelligence") or {}
    threat_labels = []
    if isinstance(intel.get("threats"), list):
        for th in intel["threats"]:
            if isinstance(th, dict) and th.get("label"):
                threat_labels.append(th["label"])

    intel_items = []
    if intel.get("abuser_score_raw"):
        intel_items.append(f"滥用等级: {esc(intel['abuser_score_raw'])}")
    rep_threat = intel.get("rep_threat")
    if rep_threat in (None, ""):
        rep_threat = intel.get("httpbl_threat")
    if rep_threat not in (None, "", 0, "0"):
        intel_items.append(f"蜜罐威胁: {esc(rep_threat)}")
    if threat_labels:
        intel_items.append(f"命中威胁: {esc(' · '.join(threat_labels))}")
    if result.get("reddit_blocked"):
        intel_items.append("Reddit: 已封禁")

    if intel_items:
        lines += ["", f"🚨 <b>威胁情报:</b> {' | '.join(intel_items)}"]

    # VPN 溯源
    vt = result.get("vpn_trace")
    if vt and isinstance(vt, dict) and (vt.get("provider_name") or vt.get("asn")):
        vt_parts = []
        if vt.get("provider_name"):
            vt_parts.append(esc(vt["provider_name"]))
        if vt.get("asn"):
            vt_parts.append(f"AS{esc(vt['asn'])}")
        if vt.get("pool_cidr"):
            vt_parts.append(esc(vt["pool_cidr"]))
        lines += ["", f"🕵️ <b>VPN 溯源:</b> {' · '.join(vt_parts)}"]

    ai_v = result.get("ai_verdict")
    if ai_v and isinstance(ai_v, dict) and ai_v.get("reasoning"):
        lines += ["", f"💡 <b>评估说明:</b> {esc(ai_v['reasoning'])}"]

    # 关联域名
    rel_domains = result.get("related_domains") or []
    if rel_domains:
        lines += ["", f"📑 <b>解析域名:</b> <code>{'</code>, <code>'.join(esc(d) for d in rel_domains[:3])}</code>"]

    if header:
        lines += [
            "",
            "📊 <b>数据源:</b>",
            '<blockquote>• <a href="https://ip.net.coffee/">Net.Coffee</a></blockquote>',
        ]

    return "\n".join(lines)


def format_short(ip: str, result: dict) -> str:
    """简短格式，适合快速查看"""
    color = _score_color(result["score"])
    tags = result.get("tags", [])
    tag_str = f" · {' '.join(tags[:3])}" if tags else ""
    if result.get("error"):
        return f"⚠️ `{ip}`: Net.Coffee 查询失败"
    score_text = f"{result['score']}/100" if result["score"] is not None else "无评分"
    return f"{color} `{ip}`: **{score_text}** ({result['risk_level']}){tag_str}"


def is_valid_ip(ip: str) -> bool:
    """校验 IPv4 或 IPv6（用 stdlib 确保全覆盖）"""
    import ipaddress
    try:
        ipaddress.ip_address(ip.strip("[]"))
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python3 ipcheck.py <IP地址>")
        sys.exit(1)

    ip_arg = sys.argv[1]
    res = check_ip(ip_arg)
    print(format_report(res))
