"""DNS record checks for a domain."""

from __future__ import annotations

import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import dns.exception
import dns.resolver

from .sender import DnsRecord, DomainStatus

LOOKUP_SECONDS = 5.0


@dataclass
class Expected:
    type: str
    name: str
    value: str
    purpose: str
    required: bool


@dataclass
class Checked:
    expected: Expected
    found: bool
    seen: list[str] = field(default_factory=list)


def records_for(
    domain: str, hostname: str, sender_records: list[DnsRecord]
) -> list[Expected]:
    """The records a domain needs, in the order the page shows them."""
    rows = [
        Expected("MX", domain, f"10 {hostname}", "Lets other servers send mail to you.", True)
    ]
    for r in sender_records:
        rows.append(
            Expected(r.type, r.name, r.value, "Lets SMTP2GO send mail for this domain.", True)
        )
    rows.append(
        Expected(
            "TXT",
            f"_dmarc.{domain}",
            "v=DMARC1; p=quarantine",
            "Tells other servers to treat forged mail as junk.",
            False,
        )
    )
    for service, port in (
        ("_imaps._tcp", 993),
        ("_submissions._tcp", 465),
        ("_caldavs._tcp", 443),
        ("_carddavs._tcp", 443),
    ):
        rows.append(
            Expected(
                "SRV",
                f"{service}.{domain}",
                f"0 1 {port} {hostname}",
                "Helps mail apps find the server.",
                False,
            )
        )
    return rows


def _norm(value: str) -> str:
    return " ".join(value.lower().rstrip(".").split())


def _lookup(exp: Expected) -> list[str]:
    """The values published for the record's name and type. Empty when none."""
    resolver = dns.resolver.Resolver()
    resolver.timeout = LOOKUP_SECONDS
    resolver.lifetime = LOOKUP_SECONDS
    try:
        answer = resolver.resolve(exp.name, exp.type)
    except (
        dns.resolver.NXDOMAIN,
        dns.resolver.NoAnswer,
        dns.resolver.NoNameservers,
        dns.exception.Timeout,
        dns.exception.DNSException,
    ):
        return []
    values = []
    for rr in answer:
        if exp.type == "TXT":
            values.append(b"".join(rr.strings).decode("utf-8", "replace"))
        else:
            values.append(rr.to_text())
    return values


def _matches(exp: Expected, seen: list[str]) -> bool:
    if exp.type == "TXT" and exp.name.startswith("_dmarc."):
        # Any DMARC policy counts. The host may choose a stricter one.
        return any(s.strip().lower().startswith("v=dmarc1") for s in seen)
    return any(_norm(s) == _norm(exp.value) for s in seen)


def check(expected: list[Expected]) -> list[Checked]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        lookups = list(pool.map(_lookup, expected))
    return [Checked(e, _matches(e, s), s) for e, s in zip(expected, lookups)]


def with_ipv6(hostnames: list[str]) -> list[str]:
    """The hostnames that have an IPv6 (AAAA) record.

    Docker passes IPv6 connections on from one inside address, so this server
    would see every IPv6 visitor as the same client.
    """
    probes = [Expected("AAAA", name, "", "", False) for name in hostnames if name]
    with ThreadPoolExecutor(max_workers=4) as pool:
        lookups = list(pool.map(_lookup, probes))
    return [p.name for p, found in zip(probes, lookups) if found]


def a_records(name: str) -> list[str]:
    """The IPv4 addresses published for a name. Empty when none."""
    return sorted(_lookup(Expected("A", name, "", "", False)))


WILDCARD_PURPOSE = "Lets each person's website work."


def wildcard_row(domain: str, hostname: str) -> Checked:
    """The *.<domain> record, found when a random name under the domain has
    the same A records as the server's hostname."""
    probe = f"moc-check-{secrets.token_hex(4)}.{domain}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        server_f = pool.submit(a_records, hostname)
        seen_f = pool.submit(a_records, probe)
        server, seen = server_f.result(), seen_f.result()
    exp = Expected(
        "A", f"*.{domain}", ", ".join(server) or "this server's address",
        WILDCARD_PURPOSE, False,
    )
    return Checked(exp, bool(server) and set(seen) == set(server), seen)


def points_at_server(domain: str, hostname: str) -> bool:
    """True when the domain's own A records are the server hostname's."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        own_f = pool.submit(a_records, domain)
        server_f = pool.submit(a_records, hostname)
        own, server = own_f.result(), server_f.result()
    return bool(server) and set(own) == set(server)


def domain_ready(checked: list[Checked], sender_status: DomainStatus | None) -> bool:
    """Mail can arrive (MX found) and leave (SMTP2GO verified the domain)."""
    mx = any(c.expected.type == "MX" and c.found for c in checked)
    return mx and sender_status is not None and sender_status.verified
