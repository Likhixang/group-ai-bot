"use strict";

const { readFileSync } = require("node:fs");
const web = require("./ipqry_web_score.cjs");

// The official website's remote-address scoring path, using only API data.
// These aliases bridge the public frontend's extracted (minified) helpers.
const {
  St: parseSource, J: aggregate, Ge: mergeLists, He: checkNeighbours,
  Ke: buildOptions, Ze: assessLease, Mn: scoreIP, Nn: voteCountry,
  parseCrowd, parseRdap, gt: classifyHostname, K: sourceResult,
  H: object, U: text, ut: formatASN, ct: peeringTypes, it: inferASN,
} = web;

function sameIP(address, ip) {
  if (typeof address !== "string") return false;
  if (address === ip) return true;
  if (!address.includes(":") || !ip.includes(":")) return false;
  try {
    return new URL(`http://[${address}]`).hostname === new URL(`http://[${ip}]`).hostname;
  } catch {
    return false;
  }
}

function asnProfile(analysis, results) {
  const asn = Number(String(analysis.asn ?? "").replace(/^AS/i, ""));
  const radar = analysis.radar?.ok ? analysis.radar : {};
  const intel = analysis.asnIntel ?? {};
  const peering = intel.peeringdb?.ok && intel.peeringdb.data?.[0];
  const routing = intel.routingStatus?.ok && intel.routingStatus.data?.data?.announced_space?.v4;
  const autnum = intel.autnum?.ok && intel.autnum.data;
  const regDate = Array.isArray(autnum?.events)
    ? text(autnum.events.find(event => event?.eventAction === "registration")?.eventDate)
    : undefined;
  const info = {
    asn, regDate, pdbType: text(peering?.info_type), pdbRatio: text(peering?.info_ratio),
    v4ips: routing?.ips == null ? undefined : web.lt(routing.ips),
    botShare: radar.bot, radarCategory: radar.category, estimatedUsers: radar.estimatedUsers,
    radarConfidence: radar.confidenceLevel, deviceShare: radar.device,
    rpki: intel.rpki?.ok ? text(intel.rpki.data?.data?.status) : undefined,
  };
  info.inferred = inferASN({
    ...info,
    names: results.map(({ source }) => source.org || source.isp).filter(Boolean),
    ipapiType: results.find(({ source }) => source.id === "ipapiis")?.asnType,
    ipinfoType: results.find(({ source }) => source.id === "ipinfo")?.asnType,
    companyTypes: results.filter(result => result.companyType)
      .map(({ source, companyType }) => ({ by: source.name, value: companyType })),
  });
  info.conflict = info.inferred.conflict?.text;
  return info;
}

function evaluate(report, lists) {
  if (report?.ok !== true || lists?.ok !== true || !Array.isArray(lists.hits)) return null;
  const rows = Object.entries(object(report.sources))
    .filter(([, entry]) => entry?.status === "success" && (entry.ip == null || sameIP(entry.ip, report.ip)))
    .map(([id, entry]) => parseSource(id, entry, entry.ms ?? 0));
  const normalizers = parseCrowd(report.ip);
  for (const [id, normalize] of Object.entries(normalizers)) {
    const entry = report.intel?.[id] ?? report.crowd?.[id];
    if (!entry?.ok || !entry.data) continue;
    const data = entry.data;
    if (id !== "sfs" && typeof data.ip === "string" && !sameIP(data.ip, report.ip)) continue;
    // Some sources spell IPv6 in expanded notation; their web parser expects the query text.
    rows.push(normalize(typeof data.ip === "string" ? { ...data, ip: report.ip } : data, entry.ms ?? 0));
  }
  const ptr = report.intel?.ptr;
  if (ptr?.ok && Array.isArray(ptr.data?.Answer)) {
    const hostname = text(ptr.data.Answer.find(record => record?.type === 12)?.data)?.replace(/\.$/, "");
    if (hostname) {
      const kind = classifyHostname(hostname);
      rows.push({ ipKind: kind, source: sourceResult("ptr", "反向解析", ptr.ms ?? 0, {
        hostname, hosting: kind === "机房" || null, mobile: kind === "移动网络" || null, geoVote: false,
      }) });
    }
  }
  const successful = rows.filter(({ source }) => source.ok);
  const evidenceKeys = ["proxy", "vpn", "tor", "hosting", "relay", "abuse", "bogon", "countryCode", "asn"];
  if (!successful.some(row => typeof row.risk === "number" ||
    evidenceKeys.some(key => row.source[key] != null))) return null;

  const profile = asnProfile(report, successful);
  const pdb = report.asnIntel?.peeringdb;
  if (pdb?.ok && typeof pdb.data?.[0]?.name === "string") {
    successful.push({ asnKind: peeringTypes[profile.pdbType], source: sourceResult(
      "peeringdb", "PeeringDB", pdb.ms ?? 0,
      { asn: formatASN(report.asn), org: text(pdb.data[0].name), geoVote: false },
    ) });
  }
  const data = aggregate(successful, null, profile, report, report.seen);
  const dnsbl = Array.isArray(report.dnsbl) ? report.dnsbl.filter(Boolean) : [];
  const hits = lists.hits.filter(Boolean).map(list => ({
    ...list, neighbours: Array.isArray(list.neighbours) ? list.neighbours : [],
  }));
  const merged = mergeLists(report.ip, data.sources, hits, dnsbl);
  const rdapEntry = report.intel?.rdap;
  const rdap = rdapEntry?.ok ? parseRdap(rdapEntry.data) : undefined;
  if (rdap?.country && !data.registrations.some(item => item.name === "RDAP")) {
    data.registrations.push({ name: "RDAP", code: rdap.country });
  }
  const org = merged.sources.find(row => row.ok && row.org)?.org || merged.sources.find(row => row.ok && row.isp)?.isp;
  const lease = assessLease(rdap, org, profile, voteCountry(merged.sources).code);
  const options = buildOptions(dnsbl, checkNeighbours(hits, data.neighbourRelays), data.risks,
    lists.asnReputation, data.neighbourRelays, lease, profile, hits, data.registrations, data);
  const score = scoreIP(merged, options);
  return { score: score.ipScore, grade: score.gradeLetter };
}

if (require.main === module) {
  const { report, lists } = JSON.parse(readFileSync(0, "utf8"));
  process.stdout.write(JSON.stringify(evaluate(report, lists)));
}

module.exports = { evaluate };
