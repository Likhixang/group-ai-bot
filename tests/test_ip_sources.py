"""双源 /ip 离线回归。真实响应夹具来源见 fixtures/ipcheck/README.md。"""
import copy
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


@pytest.fixture
def payloads():
    return {source: json.loads((FIXTURES / f"{source}.json").read_text())
            for source in iphealth.SOURCE_IDS}


@pytest.fixture
def replay(monkeypatch, payloads):
    """严格离线：只回放已采集的两个接口。"""
    def fetch(url):
        if url.startswith("https://api.ipbot.net/api/ip/health?ip="):
            return payloads["ipbot"]
        if url.startswith("https://ipx.al/") and url.endswith("/json"):
            return payloads["ipx"]
        raise AssertionError(f"Unexpected URL: {url}")
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    return payloads


def test_real_fixture_offline_replay_all_sources(replay):
    result = iphealth.check_all(IP)
    assert [s["id"] for s in result["sources"]] == ["ipbot", "ipx"]
    assert all(s["ok"] for s in result["sources"])
    assert [s["score"] for s in result["sources"]] == [100, 55]
    assert result["overall"] == 78  # 100 与 55，按 Egern 四舍五入
    assert result["score_count"] == 2
    report = iphealth.format_report(result)
    assert report.startswith("🛡 <b>IP 纯净度检测（双源）</b>")
    assert report.count("IP 纯净度检测") == 1
    assert report.index("<b>ipbot.net</b>") < report.index("<b>ipx.al</b>")
    assert "评分: 100/100" in report and "评分: 55/100" in report
    assert "参考均分: 78/100" in report
    assert "DNSBL: 0/13 命中" in report
    assert "ASN 人类流量: 1.3%" in report
    assert "情报覆盖: 3/5" in report
    assert report.endswith("口径不同，仅供参考")
    assert len(report) < 4096


@pytest.mark.parametrize("failed_source", iphealth.SOURCE_IDS)
def test_one_failure_does_not_hide_others(monkeypatch, replay, failed_source):
    original = ipcheck._fetch
    targets = {"ipbot": "api.ipbot.net", "ipx": "ipx.al"}
    def fetch(url):
        if targets[failed_source] in url:
            return {"_error": "HTTP Error 403: Forbidden"}
        return original(url)
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    result = iphealth.check_all(IP)
    assert result["score_count"] == 1
    failed = next(s for s in result["sources"] if s["id"] == failed_source)
    assert failed["ok"] is False and failed["score"] is None
    assert sum(s["ok"] for s in result["sources"]) == 1
    report = iphealth.format_report(result)
    assert f"{iphealth.SOURCE_NAMES[failed_source]} 查询失败" in report
    assert "403" in report
    expected = 55 if failed_source == "ipbot" else 100
    assert result["overall"] == expected
    assert f"参考均分: {expected}/100" in report


@pytest.mark.parametrize("payload", [None, [], "<html>403</html>", {}, {"_error": "invalid JSON"}, {"_error": ""}])
def test_all_sources_failed_no_fabricated_score(monkeypatch, payload):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: payload)
    result = iphealth.check_all(IP)
    assert not any(s["ok"] for s in result["sources"])
    assert result["score_count"] == 0 and result["overall"] is None
    report = iphealth.format_report(result)
    assert report.count("查询失败") == 2
    assert "/100" not in report
    assert "参考均分: 无评分" in report


@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
def test_unexpected_source_exception_is_isolated(monkeypatch, replay, source):
    original = ipcheck._fetch
    def fetch(url):
        match = {"ipbot": "api.ipbot.net", "ipx": "ipx.al"}[source]
        if match in url:
            raise RuntimeError("unexpected source error")
        return original(url)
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


@pytest.mark.parametrize("missing", [None, "", "bad", True, float("nan"), float("inf")])
@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
def test_missing_invalid_scores_do_not_count_as_zero_or_full(replay, missing, source):
    replay["ipbot"]["score"] = missing if source == "ipbot" else 0
    replay["ipx"]["health"]["score"] = missing if source == "ipx" else 0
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
    replay["ipx"]["health"].pop("score")
    result = iphealth.check_all(IP)
    assert all(s["ok"] for s in result["sources"])
    assert result["score_count"] == 0 and result["overall"] is None
    assert "/100" not in iphealth.format_report(result)


def test_only_designated_score_fields_are_used(replay):
    replay["ipbot"]["health"] = {"score": 1}
    replay["ipx"]["score"] = 99
    result = iphealth.check_all(IP)
    assert [s["score"] for s in result["sources"]] == [100, 55]
    assert result["overall"] == 78
    replay["ipbot"].pop("score")
    replay["ipx"]["health"].pop("score")
    result = iphealth.check_all(IP)
    assert all(s["ok"] and s["score"] is None for s in result["sources"])
    assert result["overall"] is None and result["score_count"] == 0


@pytest.mark.parametrize("source", iphealth.SOURCE_IDS)
@pytest.mark.parametrize("ip", [IP, "2001:4860:4860::8888"])
def test_exact_endpoints_and_urlencoding(monkeypatch, payloads, source, ip):
    calls = []
    data = copy.deepcopy(payloads[source])
    data["ip"] = ip
    def fetch(url):
        calls.append(url)
        return data
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    result = iphealth.query_source(source, ip)
    encoded = quote(ip, safe="")
    expected = {"ipbot": f"https://api.ipbot.net/api/ip/health?ip={encoded}",
                "ipx": f"https://ipx.al/{encoded}/json"}[source]
    assert calls == [expected]
    assert result["ok"] is True


@pytest.mark.parametrize("source", ["ipbot", "ipx"])
@pytest.mark.parametrize("returned", ["1.1.1.1", None, "not-an-ip"])
def test_sources_response_ip_validation(replay, source, returned):
    replay[source]["ip"] = returned
    result = iphealth.query_source(source, IP)
    assert result["ok"] is False and result["score"] is None
    assert "IP" in result["error"]


@pytest.mark.parametrize("source", ["ipbot", "ipx"])
def test_equivalent_ipv6_spelling_accepted(monkeypatch, payloads, source):
    payloads[source]["ip"] = "2001:4860:4860:0:0:0:0:8888"
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: payloads[source])
    assert iphealth.query_source(source, "2001:4860:4860::8888")["ok"] is True


def test_two_queries_really_start_concurrently(monkeypatch, replay):
    original = ipcheck._fetch
    barrier = Barrier(2, timeout=5)
    def fetch(url):
        barrier.wait()
        return original(url)
    monkeypatch.setattr(ipcheck, "_fetch", fetch)
    assert all(s["ok"] for s in iphealth.check_all(IP)["sources"])


def test_unknown_flags_and_optional_ipx_fields_are_not_clean(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: {"ip": IP})
    result = iphealth.check_all(IP)
    assert result["score_count"] == 0
    ipbot_rows = dict(result["sources"][0]["rows"])
    ipx_rows = dict(result["sources"][1]["rows"])
    assert ipbot_rows["代理"] == "未知"
    assert ipx_rows["DNSBL"] == "未知"
    assert ipx_rows["ASN 人类流量"] == "未知"


@pytest.mark.parametrize("human", [None, True, "50", -1, 101, float("inf"), float("nan")])
def test_ipx_invalid_human_percentage_not_fabricated(payloads, human):
    payloads["ipx"]["network"]["humanPct"] = human
    rows = dict(iphealth.normalize("ipx", payloads["ipx"])["rows"])
    assert rows["ASN 人类流量"] == "未知"


def test_dnsbl_counts_only_completed_checks(payloads):
    payloads["ipx"]["dnsbl"]["list"] = [
        {"status": "listed"}, {"status": "clean"}, {"status": "timeout"}, {}, None,
    ]
    rows = dict(iphealth.normalize("ipx", payloads["ipx"])["rows"])
    assert rows["DNSBL"] == "1/2 命中"


class _StrictHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack = []
    def handle_starttag(self, tag, attrs):
        assert tag in {"b", "code"} and not attrs
        self.stack.append(tag)
    def handle_endtag(self, tag):
        assert self.stack.pop() == tag


@pytest.mark.parametrize("huge", ['<script>alert("x")</script>&' * 2000, '🛡😀🌏' * 2000])
def test_html_escaping_and_worst_case_message_length(replay, huge):
    replay["ipbot"].update(country=huge, city=huge, isp=huge)
    replay["ipx"].update(org=huge, location={"country": huge, "city": huge},
                         type={"verdict": huge}, native={"verdict": huge})
    replay["ipx"]["health"]["grade"] = huge
    replay["ipx"]["routing"]["rpki"] = huge
    report = iphealth.format_report(iphealth.check_all(IP))
    assert len(report) < 4096
    assert len(report.encode("utf-16-le")) // 2 < 4096
    assert "<script>" not in report
    if "<script>" in huge:
        assert "&lt;script&gt;" in report
    assert all(f"<b>{name}</b>" in report for name in iphealth.SOURCE_NAMES.values())
    assert "55/100" in report
    parser = _StrictHTML()
    parser.feed(report)
    parser.close()
    assert parser.stack == []


def test_error_text_escaped_and_bounded(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: {"_error": '<bad>&"' * 2000})
    report = iphealth.format_report(iphealth.check_all(IP))
    assert report.count("查询失败") == 2
    assert "<bad>" not in report and "&lt;bad&gt;" in report
    assert len(report) < 4096
