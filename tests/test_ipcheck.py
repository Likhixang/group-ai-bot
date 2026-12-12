"""Offline contract tests for the documented IPQuery endpoints."""

import asyncio
from functools import partial

import httpx
import pytest

import ipcheck

IP = "2606:4700:4700::1111"
EXPANDED_IP = "2606:4700:4700:0:0:0:0:1111"


@pytest.mark.parametrize("text,expected", [
    ("8.8.8.8", "8.8.8.8"), ("::1", "::1"), (f"[{EXPANDED_IP}]", IP),
])
def test_parse_ip(text, expected):
    assert ipcheck.parse_ip(text) == expected


@pytest.mark.parametrize("text", [
    "", "ipqry.com", "256.1.1.1", "01.2.3.4", "1.2.3.4/24", "8.8.8.8:443",
    "[::1", "::1]", "[::1]:443", "fe80::1%eth0", "8.8.8.8/../../foo",
])
def test_parse_ip_rejects_invalid_addresses(text):
    with pytest.raises(ValueError):
        ipcheck.parse_ip(text)


def _mock_requests(monkeypatch, handler):
    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(ipcheck.httpx, "AsyncClient", client)


def test_lookup_requests_only_ipquery_and_accepts_equivalent_ipv6(monkeypatch):
    seen = set()

    def respond(request):
        assert request.method == "GET"
        assert request.url.scheme == "https" and request.url.host == "api.ipqry.com"
        assert request.headers["accept"] == "application/json"
        seen.add(request.url.path)
        if request.url.path == "/analysis":
            assert request.url.params == httpx.QueryParams(ip=IP)
            return httpx.Response(200, json={"ok": True, "ip": EXPANDED_IP})
        assert request.url.path == f"/geo/{IP}"
        assert request.url.params == httpx.QueryParams(lang="zh-CN")
        return httpx.Response(200, json={"status": "success", "query": IP, "country": "加拿大"})

    _mock_requests(monkeypatch, respond)
    geo, analysis = asyncio.run(ipcheck.lookup_ip(f"[{EXPANDED_IP}]"))
    assert seen == {"/analysis", f"/geo/{IP}"}
    assert geo["country"] == "加拿大" and analysis["ip"] == EXPANDED_IP


@pytest.mark.parametrize("failed", ["geo", "analysis"])
@pytest.mark.parametrize("error", ["status", "timeout", "html", "array", "wrong_ip", "unsuccessful"])
def test_failed_endpoint_keeps_other_result(monkeypatch, failed, error):
    def respond(request):
        path = request.url.path.split("/")[1]
        if failed == path:
            if error == "status":
                return httpx.Response(429, json={"error": "limited"})
            if error == "timeout":
                raise httpx.ReadTimeout("timeout", request=request)
            if error == "html":
                return httpx.Response(200, text="<html>Bad upstream</html>")
            if error == "array":
                return httpx.Response(200, json=[])
            if error == "wrong_ip":
                return httpx.Response(200, json={"ok": True, "status": "success", "ip": "1.1.1.1", "query": "1.1.1.1"})
            return httpx.Response(200, json={"ok": False, "status": "fail", "ip": IP, "query": IP})
        return httpx.Response(200, json={"ok": True, "status": "success", "ip": IP, "query": IP})

    _mock_requests(monkeypatch, respond)
    geo, analysis = asyncio.run(ipcheck.lookup_ip(IP))
    assert bool(geo) == (failed != "geo")
    assert bool(analysis) == (failed != "analysis")


def test_report_escapes_fields_and_counts_only_known_results():
    geo = {"country": "中国", "regionName": "上海", "city": "上海", "asn": "AS13335", "isp": "<b>&\n" * 2000}
    analysis = {"sources": {
        "a": {"status": "success", "flags": {"proxy": True, "vpn": False}},
        "b": {"status": "success", "flags": {"proxy": False, "tor": None}},
        "c": {"status": "error", "flags": {"proxy": True}},
        "d": {"status": "success", "flags": {"hosting": "true", "abuser": 0}},
    }, "dnsbl": [{"status": "listed"}, {"status": "clean"}, {"status": "fail"}, None]}
    report = ipcheck.format_report(IP, geo, analysis)
    assert "归属地：中国 · 上海\n" in report
    assert "网络：AS13335 · &lt;b&gt;&amp;" in report
    assert "代理 1/2 · VPN 0/1 · Tor 未知 · 机房 未知 · 滥用 未知" in report
    assert "DNS 黑名单：命中 1 / 已检查 2 项" in report
    assert "https://ipqry.com/iplookup/?ip=2606%3A4700%3A4700%3A%3A1111" in report
    assert len(report) < 1000


def test_report_distinguishes_missing_analysis_and_missing_flags():
    report = ipcheck.format_report("8.8.8.8", {}, {"asn": "AS15169", "dnsbl": [{"status": "fail"}]})
    assert "网络：AS15169" in report
    assert "DNS 黑名单：暂无数据" in report
    assert "代理 未知" in report
    assert "风险分析暂不可用" in ipcheck.format_report("8.8.8.8", {"country": "美国"}, {})
