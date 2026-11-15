import hashlib
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import ipfinal


def test_leading_zero_bits_matches_difficulty():
    assert ipfinal._leading_zero_bits(b"\x00\x00", 16) is True
    assert ipfinal._leading_zero_bits(b"\x00\x01", 16) is False
    assert ipfinal._leading_zero_bits(b"\x00\x80", 9) is False
    assert ipfinal._leading_zero_bits(b"\x00\x20", 10) is True


def test_solve_pow_returns_valid_nonce():
    challenge = "abc123"
    for difficulty in (0, 8, 12):
        nonce = ipfinal._solve_pow(challenge, difficulty)
        digest = hashlib.sha256(f"{challenge}:{nonce}".encode()).digest()
        assert ipfinal._leading_zero_bits(digest, difficulty) is True


def test_decrypt_roundtrip():
    challenge = "challenge-1"
    key = hashlib.sha256(f"aes:{challenge}".encode()).digest()
    iv = os.urandom(12)
    plaintext = json.dumps({"ok": True, "data": {"ip": "1.1.1.1"}}).encode()
    body = iv + AESGCM(key).encrypt(iv, plaintext, None)

    assert ipfinal._decrypt(body, challenge) == plaintext


def _payload(**overrides):
    data = {
        "ip": "203.0.113.9",
        "network": {
            "asn": "64500",
            "asOrg": "Example Network",
            "route": "203.0.113.0/24",
        },
        "ipType": "residential",
        "isNative": True,
        "humanRatio": 92.4,
        "factors": {
            "proxy": {"votes": {"a": False}, "hit": 0, "total": 1},
            "server": {"votes": {"a": True, "b": True}, "hit": 2, "total": 2},
        },
        "blacklists": [
            {"name": "Firehol", "listed": False, "source": "scamalytics"},
            {"name": "Spamhaus", "listed": True, "source": "scamalytics"},
        ],
        "score": {
            "total": 88,
            "band": "clean",
            "level": "低风险",
            "confidence": "high",
            "reasons": [
                {"type": "bad", "text": "被多个数据源识别为机房 / 托管网络"},
                {"type": "good", "text": "原生 IP：注册地与使用地一致"},
            ],
            "scenarios": [
                {"key": "tiktok", "name": "TikTok", "score": 76},
                {"key": "ai", "name": "AI 应用", "score": 91},
            ],
        },
        "updatedAt": "2026-01-01T00:00:00.000Z",
        "cached": True,
    }
    data.update(overrides)
    return {"ok": True, "data": data}


def test_query_normalizes_payload(monkeypatch):
    monkeypatch.setattr(ipfinal, "_request", lambda path: _payload())

    result = ipfinal.query("203.0.113.9")

    assert result["ok"] is True
    assert result["error"] is None
    assert result["score"] == 88
    assert result["band"] == "clean"
    assert result["confidence"] == "high"
    assert result["asn"] == "64500"
    assert result["route"] == "203.0.113.0/24"
    assert result["is_native"] is True
    assert result["human_ratio"] == 92.4
    assert [f["label"] for f in result["factors"]] == ["代理", "机房"]
    assert result["blacklists"]["total"] == 2
    assert result["blacklists"]["listed"] == ["Spamhaus"]


def test_query_reports_request_failure(monkeypatch):
    def boom(path):
        raise RuntimeError("被 Cloudflare 拦截 (HTTP 403)")

    monkeypatch.setattr(ipfinal, "_request", boom)

    result = ipfinal.query("203.0.113.9")

    assert result["ok"] is False
    assert result["score"] is None
    assert "403" in result["error"]
    report = ipfinal.format_report(result)
    assert "IPFinal 查询失败" in report


def test_query_rejects_unexpected_payload(monkeypatch):
    monkeypatch.setattr(ipfinal, "_request", lambda path: {"ok": True, "data": "oops"})

    result = ipfinal.query("203.0.113.9")

    assert result["ok"] is False
    assert result["error"] == "接口返回格式异常"


def test_format_report_renders_key_sections(monkeypatch):
    monkeypatch.setattr(ipfinal, "_request", lambda path: _payload())

    report = ipfinal.format_report(ipfinal.query("203.0.113.9"))

    assert "IPFinal" in report
    assert "评分: 88/100" in report
    assert "低风险" in report
    assert "机房 2/2" in report
    assert "命中 1/2" in report
    assert "TikTok 76" in report
    assert "住宅 · 原生 IP · 人类流量 92.4%" in report
    assert "AS64500 Example Network" in report


def test_format_report_without_header_skips_title(monkeypatch):
    monkeypatch.setattr(ipfinal, "_request", lambda path: _payload())

    result = ipfinal.query("203.0.113.9")
    full = ipfinal.format_report(result)
    body = ipfinal.format_report(result, header=False)

    assert full.startswith("🌐 <b>IPFinal 纯净度</b>")
    assert "IPFinal 纯净度" not in body
    assert "评分: 88/100" in body
