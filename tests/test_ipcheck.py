import ipcheck


def test_check_ip_ignores_non_mapping_source_payloads(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: "rate limited")

    result = ipcheck.check_ip("8.8.8.8")

    assert result["ip"] == "8.8.8.8"
    assert result["score"] is None
    assert result["error"]
    assert result["sources"]["ip.net.coffee"] == {}


def test_check_ip_parses_net_coffee_response(monkeypatch):
    sample_payload = {
        "ip": "1.1.1.1",
        "country": "Australia",
        "countryCode": "au",
        "region": "Queensland",
        "city": "South Brisbane",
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
        "rdns": "one.one.one.one",
        "ai_verdict": {
            "label": "公共 DNS 任播",
            "reasoning": "Cloudflare Public DNS",
        },
    }
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: sample_payload)

    result = ipcheck.check_ip("1.1.1.1")
    assert result["score"] == 41
    assert result["risk_level"] == "严重污染"
    assert result["is_datacenter"] is True
    assert result["asn"] == "AS13335 Cloudflare, Inc."
    assert "公共 DNS 任播" in result["tags"]

    report = ipcheck.format_report(result)
    assert "1.1.1.1" in report
    assert "Net.Coffee" in report
    assert "评分: 41/100" in report


def _lookup_payload(**overrides):
    payload = {
        "ip": "203.0.113.9",
        "country": "United States",
        "countryCode": "us",
        "registered_country": "United States",
        "registered_country_code": "us",
        "region": "California",
        "city": "Los Angeles",
        "isp": "Example ISP",
        "company_type": "isp",
        "asn": 64500,
        "asOrganization": "Example ASN",
        "trust_score": 88,
        "is_datacenter": False,
        "isResidential": True,
        "is_vpn": False,
        "is_proxy": False,
        "is_tor": False,
        "is_abuser": False,
        "is_crawler": False,
        "is_mobile": False,
        "intelligence": {"abuser_score_raw": "", "abuser_level": "safe"},
    }
    payload.update(overrides)
    return payload


def test_check_ip_detects_native_and_broadcast(monkeypatch):
    monkeypatch.setattr(ipcheck, "_fetch", lambda url: _lookup_payload())
    native = ipcheck.check_ip("203.0.113.9")
    assert native["native_status"] == "native"
    assert "原生 IP" in native["tags"]

    monkeypatch.setattr(
        ipcheck,
        "_fetch",
        lambda url: _lookup_payload(registered_country="Germany", registered_country_code="de"),
    )
    broadcast = ipcheck.check_ip("203.0.113.9")
    assert broadcast["native_status"] == "broadcast"
    assert "广播 IP" in broadcast["tags"]
    assert "广播 IP · 注册于" in ipcheck.format_report(broadcast)


def test_check_ip_skips_v2_endpoints_for_public_service(monkeypatch):
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return _lookup_payload(
            is_public_service=True,
            public_service={"service": "Example DNS", "note": "任播"},
        )

    monkeypatch.setattr(ipcheck, "_fetch", fake_fetch)
    result = ipcheck.check_ip("1.1.1.1")

    assert all("/api/ipv2/" not in url for url in calls)
    assert result["radar"] is None
    assert result["scene_scores"] is None


def test_scene_scores_penalize_datacenter_and_block_regions(monkeypatch):
    monkeypatch.setattr(
        ipcheck,
        "_fetch",
        lambda url: _lookup_payload(
            isResidential=False,
            is_datacenter=True,
            company_type="hosting",
            trust_score=90,
        ),
    )
    dc = ipcheck.check_ip("203.0.113.9")
    assert dc["scene_scores"]["ai"]["score"] <= 8

    monkeypatch.setattr(
        ipcheck,
        "_fetch",
        lambda url: _lookup_payload(country="China", countryCode="cn", registered_country_code="cn"),
    )
    cn = ipcheck.check_ip("203.0.113.9")
    assert cn["scene_scores"]["tiktok"] == {"score": 0, "blocked": True, "verdict": "地区不可用"}


def test_parse_dnsbl_filters_spamhaus_pbl():
    raw = {
        "supported": True,
        "results": [
            {"engine": "Spamhaus ZEN", "zone": "zen.spamhaus.org", "listed": True, "codes": ["127.0.0.10"]},
            {"engine": "Spamhaus ZEN", "zone": "zen.spamhaus.org", "listed": True, "codes": ["127.0.0.2"]},
            {"engine": "SpamCop BL", "zone": "bl.spamcop.net", "listed": False, "status": "nxdomain"},
            {"engine": "DroneBL", "zone": "dnsbl.dronebl.org", "listed": False, "status": "timeout"},
        ],
    }
    parsed = ipcheck._parse_dnsbl(raw)

    assert parsed["total"] == 4
    assert parsed["pbl_filtered"] == 1
    assert parsed["clean"] == 2
    assert parsed["timeout"] == 1
    assert [x["engine"] for x in parsed["listed"]] == ["Spamhaus ZEN"]


def test_parse_radar_adjusts_by_risk_signals():
    raw = {"ok": True, "human": 50.0, "range": "28d"}
    plain = ipcheck._parse_radar(raw, {"is_proxy": False, "is_vpn": False, "is_tor": False})
    assert plain["human"] == 50.0
    assert plain["bot"] == 50.0

    proxied = ipcheck._parse_radar(raw, {"is_proxy": True})
    assert proxied["human"] == 30.0
    assert proxied["bot"] == 70.0

    assert ipcheck._parse_radar({"ok": False}, {}) is None


def test_parse_bgp_keeps_top_three_upstreams():
    raw = {
        "prefix": "203.0.113.0/24",
        "paths": 42,
        "upstreams": [
            {"asn": 1, "name": "A", "share": 50.0, "tier1": True},
            {"asn": 2, "name": "B", "share": 30.0},
            {"asn": 3, "name": "C", "share": 20.0},
            {"asn": 4, "name": "D", "share": 10.0},
        ],
    }
    parsed = ipcheck._parse_bgp(raw)

    assert parsed["prefix"] == "203.0.113.0/24"
    assert [u["asn"] for u in parsed["upstreams"]] == [1, 2, 3]
    assert parsed["upstreams"][0]["tier1"] is True
    assert ipcheck._parse_bgp({"upstreams": []}) is None
