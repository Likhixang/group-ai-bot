"""双源 /ip 离线回归。真实响应夹具来源见 fixtures/ipcheck/README.md。"""
import copy
import io
import json
from html.parser import HTMLParser
from pathlib import Path
from threading import Barrier
from urllib.parse import quote

import pytest

import ipcheck
import iphealth

FIXTURES = Path(__file__).parent / "fixtures" / "ipcheck"
IP = "8.8.8.8"
IPOK_HEADING = '<b><a href="https://ipok.io">ipok.io</a></b>'


@pytest.mark.parametrize("source,user_agent", [
    ("ipbot", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    ("ipok", "group-ai-bot/1.0 (+https://github.com/Likhixang/group-ai-bot)"),
])
def test_source_request_headers_use_real_bot_identity_only_for_ipok(monkeypatch, payloads, source, user_agent):
    calls = []
    def urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(json.dumps(payloads[source]).encode())
    monkeypatch.setattr(ipcheck.urllib.request, "urlopen", urlopen)
    assert iphealth.query_source(source, IP)["ok"] is True
    assert len(calls) == 1
    request, timeout = calls[0]
    assert request.get_header("User-agent") == user_agent
    assert request.get_header("Accept") == "application/json"
    assert request.get_method() == "GET"
    assert timeout == ipcheck.TIMEOUT == 10


@pytest.fixture
def payloads():
    return {source: json.loads((FIXTURES / f"{source}.json").read_text())
            for source in iphealth.SOURCE_IDS}


@pytest.fixture
def replay(monkeypatch, payloads):
    """严格离线：只回放已采集的两个接口。"""
    def fetch(url, **kwargs):
        if url.startswith("https://api.ipbot.net/api/ip/health?ip="):
            assert kwargs == {}
            return payloads["ipbot"]
        if url.startswith("https://ipok.io/api/ip?ip="):
            assert kwargs == {"user_agent": "group-ai-bot/1.0 (+https://github.com/Likhixang/group-ai-bot)"}
            return payloads["ipok"]
        raise AssertionError(f"Unexpected URL: {url}")
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    return payloads


def test_real_fixture_offline_replay_all_sources(replay):
    result = iphealth.check_all(IP)
    assert [s["id"] for s in result["sources"]] == ["ipbot", "ipok"]
    assert all(s["ok"] for s in result["sources"])
    assert [s["score"] for s in result["sources"]] == [100, 89]
    assert result["overall"] == 95  # 100 与 89，四舍五入
    assert result["score_count"] == 2
    report = iphealth.format_report(result)
    assert report.startswith("🛡 <b>IP 纯净度检测（双源）</b>")
    assert report.count("IP 纯净度检测") == 1
    assert report.index("<b>ipbot.net</b>") < report.index(IPOK_HEADING)
    assert "评分: 100/100" in report and "评分: 89/100" in report
    assert "参考均分: 95/100" in report
    assert "DNSBL: 0/5 命中（已查 5/5）" in report
    rows = dict(result["sources"][1]["rows"])
    assert rows["位置"] == "Ashburn United States"
    assert rows["网络"] == "AS15169 · GOOGLE · Google LLC"
    assert rows["网络类型"] == rows["用途"] == "机房 IP"
    assert rows["原生性"] == "原生 IP"
    assert rows["风险信号"] == "hosting"
    assert rows["风险等级"] == "较低风险迹象 · 机房"
    assert rows["评估状态"] == "limited"
    assert "Netflix" not in report and "实时解锁" not in report
    assert report.endswith("口径不同，仅供参考")
    assert len(report) < 4096


def test_real_ipv6_fixture_unavailable_score_excluded(monkeypatch, payloads):
    ipv6 = json.loads((FIXTURES / "ipok-ipv6.json").read_text())
    ip = ipv6["geo"]["ip"]
    assert ipv6["risk"] == 10
    assert ipv6["riskAssessment"]["scoreAvailable"] is False
    payloads["ipbot"]["ip"] = ip  # 合成对照：沿用 ipbot 评分、适配同一目标
    def fetch(url, **kwargs):
        return ipv6 if url.startswith("https://ipok.io/") else payloads["ipbot"]
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    result = iphealth.check_all(ip)
    assert all(s["ok"] for s in result["sources"])
    assert [s["score"] for s in result["sources"]] == [100, None]
    assert result["overall"] == 100 and result["score_count"] == 1
    report = iphealth.format_report(result)
    assert "90/100" not in report
    assert "无评分" in report and "证据不足" in report and IPOK_HEADING in report


@pytest.mark.parametrize("failed_source", iphealth.SOURCE_IDS)
def test_one_failure_does_not_hide_others(monkeypatch, replay, failed_source):
    original = ipcheck._fetch
    targets = {"ipbot": "api.ipbot.net", "ipok": "ipok.io"}
    def fetch(url, **kwargs):
        if targets[failed_source] in url:
            return {"_error": "HTTP Error 403: Forbidden"}
        return original(url, **kwargs)
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    result = iphealth.check_all(IP)
    assert result["score_count"] == 1
    failed = next(s for s in result["sources"] if s["id"] == failed_source)
    assert failed["ok"] is False and failed["score"] is None
    assert sum(s["ok"] for s in result["sources"]) == 1
    report = iphealth.format_report(result)
    assert f"{iphealth.SOURCE_NAMES[failed_source]} 查询失败" in report
    assert "403" in report and IPOK_HEADING in report
    expected = 89 if failed_source == "ipbot" else 100
    assert result["overall"] == expected
    assert f"参考均分: {expected}/100" in report


@pytest.mark.parametrize("payload", [None, [], "<html>403</html>", {}, {"_error": "invalid JSON"}, {"_error": ""}])
def test_all_sources_failed_no_fabricated_score(monkeypatch, payload):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url, **kwargs: payload)
    result = iphealth.check_all(IP)
    assert not any(s["ok"] for s in result["sources"])
    assert result["score_count"] == 0 and result["overall"] is None
    report = iphealth.format_report(result)
    assert report.count("查询失败") == 2
    assert "/100" not in report
    assert "参考均分: 无评分" in report and IPOK_HEADING in report


@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
def test_unexpected_source_exception_is_isolated(monkeypatch, replay, source):
    original = ipcheck._fetch
    def fetch(url, **kwargs):
        match = {"ipbot": "api.ipbot.net", "ipok": "ipok.io"}[source]
        if match in url:
            raise RuntimeError("unexpected source error")
        return original(url, **kwargs)
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    result = iphealth.check_all(IP)
    assert sum(s["ok"] for s in result["sources"]) == 1
    assert "unexpected source error" in iphealth.format_report(result)


@pytest.mark.parametrize("value,expected", [
    (None, None), ("", None), ("  ", None), (True, None), (False, None),
    ([], None), ({}, None), ("not a number", None), (float("nan"), None),
    (float("inf"), None), (float("-inf"), None), ("NaN", None), ("Infinity", None),
    (0, 0), (100, 100), ("0", 0), ("85.5", 86), (55.49, 55), (55.5, 56),
    (-1, 0), (101, 100), (" 72 ", 72),
])
def test_score_parsing_matches_egern(value, expected):
    assert ipcheck.num_score(value) == expected


@pytest.mark.parametrize("risk,expected", [
    (0, 100), (100, 0), (11, 89), (10, 90), (11.5, 89), (11.51, 88),
    ("0", 100), ("100", 0), (" 11.5 ", 89),
    (None, None), ("", None), ("bad", None), (True, None), (False, None),
    ([], None), ({}, None), (float("nan"), None), (float("inf"), None),
    (float("-inf"), None), ("NaN", None), ("Infinity", None),
    (-1, None), (101, None), (-0.001, None), (100.001, None),
    ("-1", None), ("101", None), (10 ** 400, None),
])
def test_ipok_risk_conversion_contract(payloads, risk, expected):
    payloads["ipok"]["risk"] = risk
    assert iphealth.normalize("ipok", payloads["ipok"])["score"] == expected


@pytest.mark.parametrize("available", [None, False, 0, 1, "true", "false", [], {}])
def test_ipok_score_requires_strict_true(replay, available):
    replay["ipok"]["riskAssessment"]["scoreAvailable"] = available
    result = iphealth.check_all(IP)
    assert result["sources"][1]["ok"] is True
    assert result["sources"][1]["score"] is None
    assert result["overall"] == 100 and result["score_count"] == 1


@pytest.mark.parametrize("assessment", [None, [], {}, {"status": "limited"}])
def test_ipok_missing_availability_never_invents_score(replay, assessment):
    replay["ipok"]["riskAssessment"] = assessment
    result = iphealth.check_all(IP)
    assert result["sources"][1]["ok"] is True
    assert result["sources"][1]["score"] is None
    assert result["overall"] == 100 and result["score_count"] == 1


@pytest.mark.parametrize("missing", [None, "", "bad", True, float("nan"), float("inf")])
@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
def test_missing_invalid_scores_do_not_count_as_zero_or_full(replay, missing, source):
    replay["ipbot"]["score"] = missing if source == "ipbot" else 0
    replay["ipok"]["risk"] = missing if source == "ipok" else 100
    result = iphealth.check_all(IP)
    assert all(s["ok"] for s in result["sources"])
    assert [s["score"] for s in result["sources"]] == ([None, 0] if source == "ipbot" else [0, None])
    assert result["overall"] == 0 and result["score_count"] == 1
    report = iphealth.format_report(result)
    assert report.count("无评分") == 1
    assert "参考均分: 0/100" in report
    assert "100/100" not in report


def test_all_usable_sources_without_scores(replay):
    replay["ipbot"].pop("score")
    replay["ipok"].pop("risk")
    result = iphealth.check_all(IP)
    assert all(s["ok"] for s in result["sources"])
    assert result["score_count"] == 0 and result["overall"] is None
    assert "/100" not in iphealth.format_report(result)


def test_only_designated_score_fields_are_used(replay):
    replay["ipbot"]["health"] = {"score": 1}
    replay["ipok"]["score"] = 99
    replay["ipok"]["riskBreakdown"]["final"] = 99
    result = iphealth.check_all(IP)
    assert [s["score"] for s in result["sources"]] == [100, 89]
    assert result["overall"] == 95
    replay["ipbot"].pop("score")
    replay["ipok"].pop("risk")
    result = iphealth.check_all(IP)
    assert all(s["ok"] and s["score"] is None for s in result["sources"])
    assert result["overall"] is None and result["score_count"] == 0


def _set_response_ip(data, source, ip):
    (data if source == "ipbot" else data["geo"])["ip"] = ip


@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
@pytest.mark.parametrize("ip", [IP, "2001:4860:4860::8888"])
def test_exact_endpoints_and_urlencoding(monkeypatch, payloads, source, ip):
    calls = []
    data = copy.deepcopy(payloads[source])
    _set_response_ip(data, source, ip)
    def fetch(url, **kwargs):
        calls.append(url)
        return data
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    result = iphealth.query_source(source, ip)
    encoded = quote(ip, safe="")
    expected = {"ipbot": f"https://api.ipbot.net/api/ip/health?ip={encoded}",
                "ipok": f"https://ipok.io/api/ip?ip={encoded}"}[source]
    assert calls == [expected]  # 单次调用，不增加额外 API 或重试
    assert result["ok"] is True


@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
@pytest.mark.parametrize("returned", ["1.1.1.1", None, "not-an-ip"])
def test_sources_response_ip_validation(replay, source, returned):
    # 仅维护原有校验测试；IPOK 响应 IP 字段移到 geo.ip。
    _set_response_ip(replay[source], source, returned)
    result = iphealth.query_source(source, IP)
    assert result["ok"] is False and result["score"] is None
    assert "IP" in result["error"]


@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
def test_equivalent_ipv6_spelling_accepted(monkeypatch, payloads, source):
    _set_response_ip(payloads[source], source, "2001:4860:4860:0:0:0:0:8888")
    monkeypatch.setattr(ipcheck, "_fetch", lambda url, **kwargs: payloads[source])
    assert iphealth.query_source(source, "2001:4860:4860::8888")["ok"] is True


def test_two_queries_really_start_concurrently(monkeypatch, replay):
    original = ipcheck._fetch
    barrier = Barrier(2, timeout=5)
    def fetch(url, **kwargs):
        barrier.wait()
        return original(url, **kwargs)
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    assert all(s["ok"] for s in iphealth.check_all(IP)["sources"])


def test_unknown_flags_and_optional_ipok_fields_are_not_clean(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url, **kwargs: {"ip": IP, "geo": {"ip": IP}})
    result = iphealth.check_all(IP)
    assert all(s["ok"] for s in result["sources"])
    assert result["score_count"] == 0
    ipbot_rows = dict(result["sources"][0]["rows"])
    ipok_rows = dict(result["sources"][1]["rows"])
    assert ipbot_rows["代理"] == "未知"
    assert ipok_rows["DNSBL"] == "未知"
    assert ipok_rows["风险信号"] == "未知"
    assert ipok_rows["原生性"] == "未知"


@pytest.mark.parametrize("native,expected", [
    ("native", "原生 IP"), ("broadcast", "广播 IP"), ("unknown", "未知"),
    (None, "未知"), ("unexpected", "未知"),
])
def test_ipok_native_type_contract(payloads, native, expected):
    payloads["ipok"]["nativeType"] = native
    rows = dict(iphealth.normalize("ipok", payloads["ipok"])["rows"])
    assert rows["原生性"] == expected


@pytest.mark.parametrize("blocklist,expected", [
    ({"listed": ["example.test"], "checked": 3, "total": 5}, "1/3 命中（已查 3/5）"),
    ({"listed": [], "checked": 0, "total": 5}, "未知"),
    ({"listed": [], "checked": 0, "total": 0}, "未知"),
    ({"listed": [], "checked": True, "total": 5}, "未知"),
    ({"listed": [], "checked": -1, "total": 5}, "未知"),
    ({"listed": [], "checked": 6, "total": 5}, "未知"),
    ({"listed": ["a", "b"], "checked": 1, "total": 5}, "未知"),
    ({"listed": None, "checked": 3, "total": 5}, "未知"),
    ({"listed": [], "checked": "3", "total": 5}, "未知"),
    ({}, "未知"), (None, "未知"),
])
def test_ipok_blocklist_counts_only_completed_checks(payloads, blocklist, expected):
    payloads["ipok"]["blocklist"] = blocklist
    rows = dict(iphealth.normalize("ipok", payloads["ipok"])["rows"])
    assert rows["DNSBL"] == expected


class _StrictHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack = []
    def handle_starttag(self, tag, attrs):
        if tag == "a":
            assert attrs == [("href", "https://ipok.io")]
        else:
            assert tag in {"b", "code"} and not attrs
        self.stack.append(tag)
    def handle_endtag(self, tag):
        assert self.stack.pop() == tag


@pytest.mark.parametrize("huge", ['<script>alert("x")</script>&' * 2000, '🛡😀🌏' * 2000])
def test_html_escaping_and_worst_case_message_length(replay, huge):
    replay["ipbot"].update(country=huge, city=huge, isp=huge)
    replay["ipok"]["geo"].update(country=huge, city=huge, isp=huge, asName=huge, asn=huge)
    replay["ipok"].update(ipType=huge, usageType=huge, nativeType=huge, signals=[huge])
    replay["ipok"]["purityBand"]["label"] = huge
    replay["ipok"]["riskAssessment"]["status"] = huge
    report = iphealth.format_report(iphealth.check_all(IP))
    assert len(report) < 4096
    assert len(report.encode("utf-16-le")) // 2 < 4096
    assert "<script>" not in report
    if "<script>" in huge:
        assert "&lt;script&gt;" in report
    assert "<b>ipbot.net</b>" in report and IPOK_HEADING in report
    assert "89/100" in report
    parser = _StrictHTML()
    parser.feed(report)
    parser.close()
    assert parser.stack == []


def test_error_text_escaped_and_bounded(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url, **kwargs: {"_error": '<bad>&"' * 2000})
    report = iphealth.format_report(iphealth.check_all(IP))
    assert report.count("查询失败") == 2
    assert "<bad>" not in report and "&lt;bad&gt;" in report
    assert IPOK_HEADING in report
    assert len(report) < 4096
