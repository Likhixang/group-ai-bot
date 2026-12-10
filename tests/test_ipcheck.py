"""/ip 通用工具测试；HTTP 响应均为合成离线输入。"""

import io
from email.message import Message
import urllib.error

import pytest

import ipcheck


@pytest.mark.parametrize("ip", [
    "8.8.8.8", "0.0.0.0", "255.255.255.255", "::1",
    "2001:4860:4860::8888", "[2001:4860:4860::8888]", "::ffff:192.0.2.1",
])
def test_is_valid_ip_accepts_ipv4_and_ipv6(ip):
    assert ipcheck.is_valid_ip(ip) is True


@pytest.mark.parametrize("ip", [
    "", "invalid", "256.1.1.1", "1.2.3", "01.2.3.4", "1.2.3.4/24",
    "8.8.8.8:443", "2001:db8:::1", " 8.8.8.8 ",
])
def test_is_valid_ip_rejects_invalid_addresses(ip):
    assert ipcheck.is_valid_ip(ip) is False


@pytest.mark.parametrize("value,expected", [(0, 0), (55.49, 55), (55.5, 56), (77.5, 78)])
def test_round_half_up(value, expected):
    assert ipcheck._round_half_up(value) == expected


def test_fetch_requests_json_with_timeout(monkeypatch):
    calls = []

    def urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'{"ip": "8.8.8.8", "score": 100}')

    monkeypatch.setattr(ipcheck.urllib.request, "urlopen", urlopen)
    url = "https://api.ipbot.net/api/ip/health?ip=8.8.8.8"
    assert ipcheck._fetch(url) == {"ip": "8.8.8.8", "score": 100}
    assert len(calls) == 1
    request, timeout = calls[0]
    assert request.full_url == url
    assert request.get_method() == "GET"
    assert request.get_header("Accept") == "application/json"
    assert request.get_header("User-agent") == "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    assert timeout == ipcheck.TIMEOUT == 10


@pytest.mark.parametrize("raw", [b"[]", b'"rate limited"', b"null", b"100", b"true"])
def test_fetch_rejects_non_mapping_json(monkeypatch, raw):
    monkeypatch.setattr(ipcheck.urllib.request, "urlopen", lambda request, timeout: io.BytesIO(raw))
    assert ipcheck._fetch("https://ipok.io/api/ip?ip=8.8.8.8") == {"_error": "unexpected JSON response"}


@pytest.mark.parametrize("raw", [b"<html>403</html>", b"{", b"\xff"])
def test_fetch_converts_json_and_decode_errors(monkeypatch, raw):
    monkeypatch.setattr(ipcheck.urllib.request, "urlopen", lambda request, timeout: io.BytesIO(raw))
    result = ipcheck._fetch("https://ipok.io/api/ip?ip=8.8.8.8")
    assert set(result) == {"_error"} and result["_error"]


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("https://ipok.io/api/ip?ip=8.8.8.8", 403, "Forbidden", Message(), None),
    urllib.error.URLError("unreachable"), TimeoutError("timed out"),
])
def test_fetch_converts_network_errors(monkeypatch, error):
    def urlopen(request, timeout):
        raise error

    monkeypatch.setattr(ipcheck.urllib.request, "urlopen", urlopen)
    assert ipcheck._fetch("https://ipok.io/api/ip?ip=8.8.8.8") == {"_error": str(error)}
