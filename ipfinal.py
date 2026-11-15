#!/usr/bin/env python3
"""IPFinal (https://ipfinal.com) 数据源客户端。

站点前端对 ``/api/*`` 加了 PoW 挑战与响应加密保护，协议如下：

1. ``GET /api/pow``（带 ``x-client: ip-risk-client``、``ip-session``）
   返回 ``{"ok": true, "data": {"challenge", "difficulty", "ttl"}}``。
2. 计算 nonce：使 ``sha256(f"{challenge}:{nonce}")`` 的前 ``difficulty`` 位为 0。
3. 正式请求携带 ``x-client``、``ip-session``、``x-pow-challenge``、``x-pow-nonce``；
   服务端返回 428 时，响应 JSON 内会给出新的 ``pow`` 挑战，需重算后重试。
4. 响应 ``Content-Type`` 为 ``application/x-ipf-enc`` 时，用
   ``sha256(f"aes:{challenge}")`` 作为密钥、前 12 字节作为 IV 做 AES-GCM 解密。
"""

from datetime import datetime, timezone
import hashlib
import html as html_mod
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.ipfinal.com/api"
SITE_URL = "https://ipfinal.com"
CLIENT_ID = "ip-risk-client"
TIMEOUT = 25

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 风险维度中文名（顺序即展示顺序）
_FACTOR_LABELS = {
    "proxy": "代理",
    "vpn": "VPN",
    "tor": "Tor",
    "residentialProxy": "住宅代理",
    "relay": "隐私中继",
    "server": "机房",
    "abuse": "滥用",
    "attacker": "攻击者",
    "spam": "垃圾邮件",
    "bot": "机器人",
    "crawler": "爬虫",
    "bogon": "保留地址",
}

# 评分类别 → (图标, 中文描述)；类别来自站点 score.band
_BAND_STYLE = {
    "pristine": ("🟢", "极纯净"),
    "clean": ("🟢", "纯净"),
    "normal": ("🟡", "正常"),
    "low": ("🟠", "低风险"),
    "medium": ("🔴", "中风险"),
    "high": ("❌", "高风险"),
}

_CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低"}

_IP_TYPE_LABELS = {
    "hosting": "机房",
    "datacenter": "机房",
    "residential": "住宅",
    "business": "企业",
    "mobile": "移动网络",
    "edu": "教育网",
    "gov": "政府",
    "cdn": "CDN",
}

# 复用 pow 挑战的时间窗，避免每次查询都换取挑战
_SESSION_ID = secrets.token_hex(12)
_pow_ctx = {"challenge": "", "nonce": "", "expires_at": 0.0}


def _leading_zero_bits(digest: bytes, difficulty: int) -> bool:
    """判断 SHA-256 摘要前 difficulty 位是否全为 0"""
    full, rem = divmod(int(difficulty), 8)
    if full > len(digest):
        return False
    if any(b != 0 for b in digest[:full]):
        return False
    if rem == 0:
        return True
    return (digest[full] >> (8 - rem)) == 0


def _solve_pow(challenge: str, difficulty: int) -> str:
    """求满足难度要求的最小 nonce"""
    if not difficulty:
        return "0"
    base = f"{challenge}:"
    nonce = 0
    while nonce < 10**9:
        for cand in range(nonce, nonce + 256):
            digest = hashlib.sha256(f"{base}{cand}".encode()).digest()
            if _leading_zero_bits(digest, difficulty):
                return str(cand)
        nonce += 256
    raise RuntimeError("PoW 计算失败")


def _decrypt(body: bytes, challenge: str) -> bytes:
    """AES-GCM 解密 application/x-ipf-enc 响应"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(body) < 29:
        raise ValueError("加密响应长度异常")
    key = hashlib.sha256(f"aes:{challenge}".encode()).digest()
    return AESGCM(key).decrypt(body[:12], body[12:], None)


def _http_get(url: str, headers: dict, timeout: int = TIMEOUT):
    """返回 (status, headers, body)；HTTP 错误也读出 body 供重试判定"""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()
    except Exception as exc:  # 网络层错误统一转成请求失败
        raise RuntimeError(str(exc)) from exc


def _base_headers() -> dict:
    return {
        "User-Agent": _USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "x-client": CLIENT_ID,
        "ip-session": _SESSION_ID,
        "Origin": SITE_URL,
        "Referer": f"{SITE_URL}/en/ip/",
    }


def _refresh_pow(force: bool = False) -> dict:
    """获取（或复用）PoW 挑战并求解"""
    now = time.time()
    if not force and _pow_ctx["nonce"] and _pow_ctx["expires_at"] > now:
        return _pow_ctx

    status, _, body = _http_get(f"{API_BASE}/pow", _base_headers(), timeout=15)
    if status != 200:
        raise RuntimeError(f"PoW 挑战获取失败 (HTTP {status})")
    payload = json.loads(body.decode())
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not data.get("challenge"):
        raise RuntimeError("PoW 挑战响应异常")

    challenge = str(data["challenge"])
    difficulty = int(data.get("difficulty") or 0)
    ttl = int(data.get("ttl") or 600)
    _pow_ctx.update(
        {
            "challenge": challenge,
            "nonce": _solve_pow(challenge, difficulty),
            "expires_at": now + max(30, ttl - 30),
        }
    )
    return _pow_ctx


def _request(path: str) -> dict:
    """带 PoW 与自动解密的 GET JSON 请求"""
    url = f"{API_BASE}/{path.lstrip('/')}"
    last_error = "unknown error"

    for attempt in range(4):
        ctx = _refresh_pow(force=attempt > 0 and "428" in last_error)
        headers = _base_headers()
        if ctx.get("challenge"):
            headers["x-pow-challenge"] = ctx["challenge"]
            headers["x-pow-nonce"] = ctx["nonce"]

        status, resp_headers, body = _http_get(url, headers)
        content_type = ""
        for key, value in resp_headers.items():
            if key.lower() == "content-type":
                content_type = str(value).lower()
                break

        if status == 428:
            # 挑战过期：响应体里带新挑战
            try:
                payload = json.loads(body.decode())
            except Exception:
                payload = {}
            pow_data = payload.get("pow") if isinstance(payload, dict) else None
            if isinstance(pow_data, dict) and pow_data.get("challenge"):
                _pow_ctx.update(
                    {
                        "challenge": str(pow_data["challenge"]),
                        "nonce": _solve_pow(
                            str(pow_data["challenge"]), int(pow_data.get("difficulty") or 0)
                        ),
                        "expires_at": time.time()
                        + max(30, int(pow_data.get("ttl") or 600) - 30),
                    }
                )
                last_error = "428 pow refresh"
                continue
            last_error = "428 without pow challenge"
            continue

        if status == 403:
            raise RuntimeError("被 Cloudflare 拦截 (HTTP 403)")
        if status >= 400:
            last_error = f"HTTP {status}"
            continue

        if content_type.startswith("application/x-ipf-enc"):
            body = _decrypt(body, ctx["challenge"])

        payload = json.loads(body.decode())
        if isinstance(payload, dict) and payload.get("ok") is False:
            raise RuntimeError(str(payload.get("error") or "接口返回失败"))
        return payload

    raise RuntimeError(f"请求失败: {last_error}")


def _relative_time(iso_ts) -> str:
    """把 ISO 时间转成「x 分钟前」这类相对描述"""
    if not iso_ts:
        return ""
    try:
        text = str(iso_ts).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return ""
    if delta < 0:
        delta = 0
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    return f"{int(delta // 86400)} 天前"


def _band_icon(band: str, score) -> str:
    style = _BAND_STYLE.get(str(band or "").lower())
    if style:
        return style[0]
    if isinstance(score, (int, float)):
        if score >= 90:
            return "🟢"
        if score >= 70:
            return "🟡"
        if score >= 50:
            return "🟠"
        if score >= 30:
            return "🔴"
    return "❌"


def _band_label(band: str, level: str) -> str:
    style = _BAND_STYLE.get(str(band or "").lower())
    return level or (style[1] if style else "")


def query(ip: str) -> dict:
    """查询 IPFinal 的 IP 报告，返回归一化结构（失败时 ok=False 并带 error）"""
    clean_ip = str(ip).strip("[]")
    result = {
        "ip": clean_ip,
        "ok": False,
        "error": None,
        "score": None,
        "level": "",
        "band": "",
        "confidence": "",
        "reasons": [],
        "scenarios": [],
        "factors": [],
        "blacklists": {"total": 0, "listed": []},
        "ip_type": "",
        "is_native": None,
        "human_ratio": None,
        "asn": "",
        "as_org": "",
        "route": "",
        "cached": False,
        "updated_at": "",
    }

    try:
        payload = _request(f"/report/{urllib.parse.quote(clean_ip, safe='')}")
    except Exception as exc:
        result["error"] = str(exc)
        return result

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        result["error"] = "接口返回格式异常"
        return result

    result["ok"] = True

    score_block = data.get("score") if isinstance(data.get("score"), dict) else {}
    total = score_block.get("total")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        result["score"] = int(total)
    result["level"] = str(score_block.get("level") or "")
    result["band"] = str(score_block.get("band") or "")
    result["confidence"] = str(score_block.get("confidence") or "")

    for reason in score_block.get("reasons") or []:
        if isinstance(reason, dict) and reason.get("text"):
            result["reasons"].append(
                {"type": str(reason.get("type") or ""), "text": str(reason["text"])}
            )

    for scene in score_block.get("scenarios") or []:
        if not isinstance(scene, dict):
            continue
        value = scene.get("score")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result["scenarios"].append({"name": str(scene.get("name") or ""), "score": int(value)})

    factors = data.get("factors") if isinstance(data.get("factors"), dict) else {}
    for key, label in _FACTOR_LABELS.items():
        item = factors.get(key)
        if not isinstance(item, dict):
            continue
        hit = item.get("hit")
        total_votes = item.get("total")
        result["factors"].append(
            {
                "key": key,
                "label": label,
                "hit": int(hit) if isinstance(hit, (int, float)) and not isinstance(hit, bool) else 0,
                "total": int(total_votes)
                if isinstance(total_votes, (int, float)) and not isinstance(total_votes, bool)
                else 0,
            }
        )

    blacklists = data.get("blacklists") or []
    if isinstance(blacklists, list):
        result["blacklists"]["total"] = len([b for b in blacklists if isinstance(b, dict)])
        result["blacklists"]["listed"] = [
            str(b.get("name") or "")
            for b in blacklists
            if isinstance(b, dict) and b.get("listed") and b.get("name")
        ]

    result["ip_type"] = str(data.get("ipType") or "")
    native = data.get("isNative")
    if isinstance(native, bool):
        result["is_native"] = native
    human = data.get("humanRatio")
    if isinstance(human, (int, float)) and not isinstance(human, bool):
        result["human_ratio"] = round(float(human), 1)

    network = data.get("network") if isinstance(data.get("network"), dict) else {}
    result["asn"] = str(network.get("asn") or "")
    result["as_org"] = str(network.get("asOrg") or "")
    result["route"] = str(network.get("route") or "")

    result["cached"] = bool(data.get("cached"))
    result["updated_at"] = _relative_time(data.get("updatedAt"))
    return result


def format_report(result: dict, header: bool = True) -> str:
    """格式化为 Telegram HTML 片段（header=False 时不含标题行）"""

    def esc(value) -> str:
        return html_mod.escape(str(value if value is not None else ""))

    ip = result.get("ip", "")
    lines = []

    if header:
        lines.append("🌐 <b>IPFinal 纯净度</b>")
        lines.append(f"📍 <code>{esc(ip)}</code>")
        lines.append("")

    if not result.get("ok"):
        lines.append(f"⚠️ IPFinal 查询失败: {esc(result.get('error') or '未知错误')}")
        return "\n".join(lines)

    score = result.get("score")
    icon = _band_icon(result.get("band"), score)
    level = _band_label(result.get("band"), result.get("level"))
    score_text = f"{score}/100" if isinstance(score, int) else "暂无"
    head = f"{icon} <b>评分: {score_text}</b>"
    if level:
        head += f" — {esc(level)}"
    confidence = _CONFIDENCE_LABELS.get(str(result.get("confidence") or "").lower())
    if confidence:
        head += f" · 置信度 {confidence}"
    lines.append(head)

    for reason in result.get("reasons") or []:
        mark = "⚠️" if reason.get("type") == "bad" else "✅"
        lines.append(f"{mark} {esc(reason.get('text'))}")

    factors = result.get("factors") or []
    hits = [f for f in factors if f.get("hit")]
    if hits:
        detail = " · ".join(f"{esc(f['label'])} {f['hit']}/{f['total']}" for f in hits)
        lines.append(f"🔍 <b>风险命中:</b> {detail}")
    elif factors:
        lines.append("🔍 <b>风险命中:</b> ✅ 全部未命中")

    black = result.get("blacklists") or {}
    total_black = black.get("total") or 0
    listed = black.get("listed") or []
    if total_black:
        if listed:
            names = ", ".join(esc(n) for n in listed[:6])
            lines.append(f"🛡 <b>黑名单:</b> ❌ 命中 {len(listed)}/{total_black}（{names}）")
        else:
            lines.append(f"🛡 <b>黑名单:</b> ✅ {total_black}/{total_black} 未命中")

    scenarios = result.get("scenarios") or []
    if scenarios:
        parts = [f"{esc(s['name'])} {s['score']}" for s in scenarios if s.get("name")]
        if parts:
            lines.append(f"🎯 <b>场景评分:</b> {' · '.join(parts)}")

    type_parts = []
    ip_type = _IP_TYPE_LABELS.get(str(result.get("ip_type") or "").lower(), result.get("ip_type") or "")
    if ip_type:
        type_parts.append(esc(ip_type))
    native = result.get("is_native")
    if native is True:
        type_parts.append("原生 IP")
    elif native is False:
        type_parts.append("非原生")
    if result.get("human_ratio") is not None:
        type_parts.append(f"人类流量 {result['human_ratio']}%")
    if type_parts:
        lines.append(f"🧩 <b>属性:</b> {' · '.join(type_parts)}")

    asn = result.get("asn") or ""
    if asn:
        asn_text = f"AS{esc(asn)}"
        if result.get("as_org"):
            asn_text += f" {esc(result['as_org'])}"
        if result.get("route"):
            asn_text += f" · {esc(result['route'])}"
        lines.append(f"🔗 <b>ASN:</b> {asn_text}")

    stamp = result.get("updated_at") or ""
    if stamp:
        suffix = "（缓存）" if result.get("cached") else ""
        lines.append(f"🕒 <b>数据更新:</b> {esc(stamp)}{suffix}")

    link = f"{SITE_URL}/ip?q={urllib.parse.quote(str(ip), safe='')}"
    lines.append(f'📊 <b>数据源:</b> <a href="{esc(link)}">IPFinal</a>')
    return "\n".join(lines)
