"""双源 /ip 报告拼接回归测试"""
import importlib
import os
import sys

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("AI_API_KEY", "test-key")
os.environ.setdefault("AI_BASE_URL", "http://127.0.0.1:8090/v1")
os.environ.setdefault("DS_MODEL", "deepseek-v4-flash")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import ipcheck  # noqa: E402
import ipfinal  # noqa: E402

bot = importlib.import_module("bot")


def _netcoffee_payload(**overrides):
    payload = {
        "ip": "1.1.1.1",
        "country": "Australia",
        "countryCode": "AU",
        "region": "Queensland",
        "city": "Brisbane",
        "isp": "Cloudflare, Inc.",
        "asn": 13335,
        "asOrganization": "Cloudflare, Inc.",
        "trust_score": 41,
        "is_datacenter": True,
        "isResidential": False,
        "is_vpn": False,
        "is_proxy": False,
        "is_tor": False,
        "is_abuser": False,
        "is_crawler": False,
        "is_mobile": False,
    }
    payload.update(overrides)
    return payload


def _ipfinal_payload():
    return {
        "ok": True,
        "data": {
            "ip": "1.1.1.1",
            "network": {"asn": "13335", "asOrg": "Cloudflare, Inc.", "route": "1.1.1.0/24"},
            "ipType": "hosting",
            "isNative": None,
            "factors": {"server": {"votes": {"a": True}, "hit": 1, "total": 1}},
            "blacklists": [{"name": "ipdata", "listed": True, "source": "ipdata"}],
            "score": {
                "total": 64,
                "band": "low",
                "level": "低风险",
                "confidence": "medium",
                "reasons": [{"type": "bad", "text": "被多个数据源识别为机房 / 托管网络"}],
                "scenarios": [{"key": "tiktok", "name": "TikTok", "score": 38}],
            },
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "cached": True,
        },
    }


def test_dual_report_contains_both_sources(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: _netcoffee_payload())
    monkeypatch.setattr(ipfinal, "_request", lambda path: _ipfinal_payload())

    nc_result = ipcheck.check_ip("1.1.1.1")
    ipf_result = ipfinal.query("1.1.1.1")
    report = bot._format_ip_dual_report("1.1.1.1", nc_result, ipf_result)

    assert report.startswith("🛡 <b>IP 纯净度检测（双源）</b>")
    assert "<b>Net.Coffee</b>" in report
    assert "<b>IPFinal</b>" in report
    assert "评分: 41/100" in report
    assert "评分: 64/100" in report
    # 各分段标题只保留一次，避免与子报告重复
    assert report.count("IP 纯净度检测") == 1
    assert "IPFinal 纯净度" not in report


def test_dual_report_handles_netcoffee_failure(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: "rate limited")
    monkeypatch.setattr(ipfinal, "_request", lambda path: _ipfinal_payload())

    nc_result = ipcheck.check_ip("1.1.1.1")
    ipf_result = ipfinal.query("1.1.1.1")
    report = bot._format_ip_dual_report("1.1.1.1", nc_result, ipf_result)

    assert "Net.Coffee 查询失败" in report
    assert "评分: 64/100" in report
    assert "100/100" not in report


def test_dual_report_handles_ipfinal_failure(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: _netcoffee_payload())

    def boom(path):
        raise RuntimeError("被 Cloudflare 拦截 (HTTP 403)")

    monkeypatch.setattr(ipfinal, "_request", boom)

    nc_result = ipcheck.check_ip("1.1.1.1")
    ipf_result = ipfinal.query("1.1.1.1")
    report = bot._format_ip_dual_report("1.1.1.1", nc_result, ipf_result)

    assert "评分: 41/100" in report
    assert "IPFinal 查询失败" in report
