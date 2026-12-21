"""Stalwart management API client.

All state about domains, people, addresses and passwords lives in Stalwart.
This module reads and writes it over Stalwart's JMAP management API
(POST /jmap/ with the admin sign-in).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

import httpx

USING = ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"]
TIMEOUT = 15.0
DAY_MS = 86_400_000
THROTTLE_PREFIX = "moc-"


class StalwartError(Exception):
    """A method error returned by Stalwart (or a failed HTTP call)."""

    def __init__(self, type: str, description: str):
        super().__init__(f"{type}: {description}")
        self.type = type
        self.description = description


class ReloadPending(StalwartError):
    """The change is stored, but Stalwart did not apply it yet."""


@dataclass
class Domain:
    id: str
    name: str
    is_default: bool


@dataclass
class Person:
    id: str
    address: str
    name: str
    extra_addresses: list[str] = field(default_factory=list)
    has_password: bool = False
    used_bytes: int = 0
    role: str = "User"
    # The name the host typed, without the account-name fallback in `name`.
    display_name: str = ""


def is_hidden(person: Person) -> bool:
    """The mail server's own accounts (admin, postmaster) are not people the
    host manages."""
    local = person.address.partition("@")[0].lower()
    return person.role != "User" or local == "postmaster"


class Stalwart:
    def __init__(self, base_url: str, user: str, secret: str):
        self.base_url = base_url.rstrip("/")
        self._auth = (user, secret)
        self._http = httpx.Client(timeout=TIMEOUT)

    # ---- transport -------------------------------------------------------

    def call(self, calls: list[list]) -> list[list]:
        """Send method calls and return the method responses.

        Raises StalwartError for an HTTP failure or a method error response.
        """
        try:
            resp = self._http.post(
                f"{self.base_url}/jmap/",
                auth=self._auth,
                json={"using": USING, "methodCalls": calls},
            )
        except httpx.HTTPError as exc:
            raise StalwartError("connection", str(exc) or type(exc).__name__) from exc
        if resp.status_code != 200:
            raise StalwartError("http", f"status {resp.status_code}")
        try:
            responses = resp.json()["methodResponses"]
        except (ValueError, KeyError) as exc:
            raise StalwartError("response", "unreadable reply") from exc
        for name, args, _ in responses:
            if name == "error":
                raise StalwartError(
                    args.get("type", "error"), args.get("description", "")
                )
        return responses

    def _one(self, method: str, args: dict) -> dict:
        return self.call([[method, args, "0"]])[0][1]

    def _get(self, method: str, ids: list[str] | None) -> list[dict]:
        return self._one(method, {"ids": ids}).get("list", [])

    def _set(self, method: str, args: dict) -> dict:
        """Run a /set call and raise if any create, update or destroy failed."""
        result = self._one(method, args)
        for key in ("notCreated", "notUpdated", "notDestroyed"):
            for err in (result.get(key) or {}).values():
                raise StalwartError(
                    err.get("type", "error"), err.get("description", "")
                )
        return result

    # ---- domains ---------------------------------------------------------

    def _default_domain_id(self) -> str | None:
        rows = self._get("x:SystemSettings/get", ["singleton"])
        return rows[0].get("defaultDomainId") if rows else None

    def domains(self) -> list[Domain]:
        default = self._default_domain_id()
        return [
            Domain(r["id"], r["name"], r["id"] == default)
            for r in self._get("x:Domain/get", None)
        ]

    def domain_by_name(self, name: str) -> Domain | None:
        for d in self.domains():
            if d.name.lower() == name.lower():
                return d
        return None

    def create_domain(self, name: str) -> str:
        """Create a domain with certificate management off. Returns its id."""
        result = self._set(
            "x:Domain/set",
            {
                "create": {
                    "d": {
                        "name": name,
                        # Certificates only for the default domain, and no
                        # Stalwart DKIM keys: the sending service signs.
                        "certificateManagement": {"@type": "Manual"},
                        "dkimManagement": {"@type": "Manual"},
                    }
                }
            },
        )
        return result["created"]["d"]["id"]

    def destroy_domain(self, domain_id: str) -> None:
        """Delete a domain. DKIM keys that belong to it are deleted first."""
        result = self._one("x:Domain/set", {"destroy": [domain_id]})
        err = (result.get("notDestroyed") or {}).get(domain_id)
        if not err:
            return
        linked = err.get("linkedObjects") or []
        keys = [o["id"] for o in linked if o.get("object") == "DkimSignature"]
        if err.get("type") != "objectIsLinked" or len(keys) != len(linked):
            raise StalwartError(err.get("type", "error"), err.get("description", ""))
        self._set("x:DkimSignature/set", {"destroy": keys})
        self._set("x:Domain/set", {"destroy": [domain_id]})

    def dns_zone(self, domain_id: str) -> str:
        rows = self._get("x:Domain/get", [domain_id])
        if not rows:
            raise StalwartError("notFound", "domain not found")
        return rows[0].get("dnsZoneFile") or ""

    # ---- people ----------------------------------------------------------

    def _domain_names(self) -> dict[str, str]:
        return {r["id"]: r["name"] for r in self._get("x:Domain/get", None)}

    def _person(self, row: dict, names: dict[str, str]) -> Person:
        extra = []
        for alias in (row.get("aliases") or {}).values():
            domain = names.get(alias.get("domainId"))
            if domain:
                extra.append(f"{alias['name']}@{domain}")
        return Person(
            id=row["id"],
            address=row.get("emailAddress") or "",
            name=row.get("description") or row.get("name") or "",
            extra_addresses=extra,
            has_password=bool(row.get("credentials")),
            used_bytes=int(row.get("usedDiskQuota") or 0),
            role=(row.get("roles") or {}).get("@type") or "User",
            display_name=row.get("description") or "",
        )

    def people(self) -> list[Person]:
        names = self._domain_names()
        return [
            self._person(r, names)
            for r in self._get("x:Account/get", None)
            if r.get("@type") == "User"
        ]

    def person(self, person_id: str) -> Person:
        rows = self._get("x:Account/get", [person_id])
        if not rows:
            raise StalwartError("notFound", "person not found")
        return self._person(rows[0], self._domain_names())

    def find_by_address(self, address: str) -> Person | None:
        wanted = address.strip().lower()
        for p in self.people():
            if p.address.lower() == wanted:
                return p
            if wanted in (a.lower() for a in p.extra_addresses):
                return p
        return None

    def create_person(self, local: str, domain_id: str, name: str) -> str:
        """Create a person with no credentials. Returns the id.

        `local` is the account name and main address local part. `name` is the
        display name, kept in the account description.
        """
        result = self._set(
            "x:Account/set",
            {
                "create": {
                    "p": {
                        "@type": "User",
                        "name": local,
                        "domainId": domain_id,
                        "description": name,
                        "credentials": {},
                    }
                }
            },
        )
        return result["created"]["p"]["id"]

    def set_addresses(self, person_id: str, extra: list[tuple[str, str]]) -> None:
        aliases = {
            str(i): {"name": local, "domainId": domain_id}
            for i, (local, domain_id) in enumerate(extra)
        }
        self._set("x:Account/set", {"update": {person_id: {"aliases": aliases}}})

    def set_password(self, person_id: str, password: str) -> None:
        self._set(
            "x:Account/set",
            {
                "update": {
                    person_id: {
                        "credentials": {
                            "0": {"@type": "Password", "secret": password}
                        }
                    }
                }
            },
        )

    def clear_password(self, person_id: str) -> None:
        self._set("x:Account/set", {"update": {person_id: {"credentials": {}}}})

    def destroy_person(self, person_id: str) -> None:
        self._set("x:Account/set", {"destroy": [person_id]})

    def check_password(self, address: str, password: str) -> bool:
        """True when Stalwart accepts the sign-in, False on 401, else raises."""
        try:
            resp = self._http.get(
                f"{self.base_url}/jmap/session", auth=(address, password)
            )
        except httpx.HTTPError as exc:
            raise StalwartError("connection", str(exc) or type(exc).__name__) from exc
        if resp.status_code == 200:
            return True
        if resp.status_code == 401:
            return False
        raise StalwartError("http", f"status {resp.status_code}")

    # ---- sending limits --------------------------------------------------

    def set_send_limits(self, default_per_day: int, overrides: dict[str, int]) -> None:
        """Replace the front's throttles on sending per signed-in address.

        One throttle "moc-default" covers everyone except postmaster@ and the
        overridden addresses. One throttle "moc-person-<address>" per override.
        Throttles whose description does not start with "moc-" are left alone.
        The new throttles are created before the old ones are destroyed, so a
        refused change leaves the old limits in place. Stalwart then reads its
        settings again so the limits apply at once.
        """
        limits = {a.strip().lower(): int(n) for a, n in overrides.items()}
        for a in limits:
            _check_address(a)
        old = [r["id"] for r in self.send_limits()]
        excluded = ["!starts_with(authenticated_as, 'postmaster@')"] + [
            f"authenticated_as != '{a}'" for a in sorted(limits)
        ]
        create: dict[str, dict] = {
            "default": _throttle(
                "moc-default",
                int(default_per_day),
                "!is_empty(authenticated_as) && " + " && ".join(excluded),
            )
        }
        for i, a in enumerate(sorted(limits)):
            create[f"p{i}"] = _throttle(
                f"moc-person-{a}", limits[a], f"authenticated_as == '{a}'"
            )
        result = self._one("x:MtaInboundThrottle/set", {"create": create})
        made = [v["id"] for v in (result.get("created") or {}).values()]
        for err in (result.get("notCreated") or {}).values():
            if made:
                self._one("x:MtaInboundThrottle/set", {"destroy": made})
            raise StalwartError(err.get("type", "error"), err.get("description", ""))
        if old:
            self._set("x:MtaInboundThrottle/set", {"destroy": old})
        # Checked on Stalwart v1: throttles apply only after a settings reload.
        self.reload()

    def send_limits(self) -> list[dict]:
        """The front's own throttles as stored."""
        return [
            r
            for r in self._get("x:MtaInboundThrottle/get", None)
            if (r.get("description") or "").startswith(THROTTLE_PREFIX)
        ]

    def daily_limits(self) -> tuple[int | None, dict[str, int]]:
        """The default daily limit (None if unset) and each person's own limit."""
        default = None
        overrides: dict[str, int] = {}
        for r in self.send_limits():
            desc = r.get("description") or ""
            count = (r.get("rate") or {}).get("count")
            if not isinstance(count, int):
                continue
            if desc == "moc-default":
                default = count
            elif desc.startswith("moc-person-"):
                overrides[desc[len("moc-person-"):]] = count
        return default, overrides

    # ---- outgoing route --------------------------------------------------

    def _relay(self, name: str) -> dict | None:
        for row in self._get("x:MtaRoute/get", None):
            if row.get("name") == name:
                return row
        return None

    def has_relay(self, name: str) -> bool:
        return self._relay(name) is not None

    def relay_user(self, name: str) -> str | None:
        """The sign-in user name of the relay route `name`, or None."""
        row = self._relay(name)
        if not row:
            return None
        return (row.get("auth") or {}).get("username")

    def set_relay(
        self, name: str, host: str, port: int, username: str, password: str
    ) -> None:
        """Create or replace an SMTP relay route with implicit TLS and a sign-in.

        The password is stored inside Stalwart as a plain secret value.
        """
        body = {
            "@type": "Relay",
            "name": name,
            "host": host,
            "port": port,
            "protocol": "smtp",
            "implicitTls": True,
            "auth": {
                "@type": "Basic",
                "username": username,
                "secret": {"@type": "Value", "secret": password},
            },
        }
        existing = self._relay(name)
        if existing:
            # Stalwart refuses an update that names the route (read-only).
            body.pop("name")
            self._set("x:MtaRoute/set", {"update": {existing["id"]: body}})
        else:
            self._set("x:MtaRoute/set", {"create": {"r": body}})

    def remove_relay(self, name: str) -> None:
        row = self._relay(name)
        if row:
            self._set("x:MtaRoute/set", {"destroy": [row["id"]]})

    def outbound_else(self) -> str | None:
        """The expression the outgoing rule uses for non-local mail."""
        rows = self._get("x:MtaOutboundStrategy/get", ["singleton"])
        return ((rows[0].get("route") or {}).get("else")) if rows else None

    def set_outbound_else(self, expression: str) -> None:
        """Mail for local domains stays local. Everything else uses `expression`."""
        self._set(
            "x:MtaOutboundStrategy/set",
            {
                "update": {
                    "singleton": {
                        "route": {
                            "match": {
                                "0": {
                                    "if": "is_local_domain(rcpt_domain)",
                                    "then": "'local'",
                                }
                            },
                            "else": expression,
                        }
                    }
                }
            },
        )

    def set_outbound_route(self, route: str) -> None:
        """Mail for local domains stays local. Everything else uses `route`."""
        if not route.isalnum():
            raise ValueError("route name cannot be used in a rule")
        self.set_outbound_else(f"'{route}'")

    # ---- blocked addresses -----------------------------------------------

    def blocked_ips(self) -> list[dict]:
        """Addresses Stalwart refuses: address, reason, createdAt, expiresAt."""
        return self._get("x:BlockedIp/get", None)

    def unblock_ip(self, block_id: str) -> None:
        """Delete a block and make Stalwart stop enforcing it now.

        Raises ReloadPending when the block is deleted but the reload failed,
        so Stalwart still enforces it until reload_blocked_ips succeeds.
        """
        self._set("x:BlockedIp/set", {"destroy": [block_id]})
        try:
            self.reload_blocked_ips()
        except StalwartError as exc:
            raise ReloadPending(exc.type, exc.description) from exc

    def reload_blocked_ips(self) -> None:
        """Make Stalwart read its list of blocked addresses again."""
        self._action("ReloadBlockedIps")

    # ---- reload ----------------------------------------------------------

    def _action(self, kind: str) -> None:
        result = self._one("x:Action/set", {"create": {"r": {"@type": kind}}})
        for err in (result.get("notCreated") or {}).values():
            raise StalwartError(err.get("type", "error"), err.get("description", ""))

    def reload(self) -> None:
        """Ask Stalwart to read its settings again (x:Action ReloadSettings)."""
        self._action("ReloadSettings")


# ---- calendar sharing (WebDAV ACL, signed in as the calendar's owner) --------

DAV = "DAV:"
_PROPFIND_ACL = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<D:propfind xmlns:D="DAV:"><D:prop><D:acl/></D:prop></D:propfind>'
)


class WrongPassword(Exception):
    """Stalwart refused the person's own sign-in."""


def calendar_path(address: str) -> str:
    return f"/dav/cal/{quote(address.lower(), safe='')}/default/"


def principal_path(address: str) -> str:
    return f"/dav/pal/{quote(address.lower(), safe='')}/"


def _same_href(a: str, b: str) -> bool:
    def norm(h: str) -> str:
        path = urlsplit(h.strip()).path or h.strip()
        return unquote(path).rstrip("/").lower()

    return norm(a) == norm(b)


@dataclass
class Share:
    address: str
    can_edit: bool


def _read_acl(http: httpx.Client, url: str, auth: tuple[str, str]) -> list[ET.Element]:
    """The calendar's own ACL entries (not protected, not inherited).

    Raises WrongPassword on 401 and StalwartError for anything else that fails.
    """
    resp = http.request(
        "PROPFIND",
        url,
        auth=auth,
        headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        content=_PROPFIND_ACL,
    )
    if resp.status_code == 401:
        raise WrongPassword()
    if resp.status_code != 207:
        raise StalwartError("dav", f"reading the calendar's sharing: status {resp.status_code}")
    try:
        root = ET.fromstring(resp.content)
    except ET.ParseError as exc:
        raise StalwartError("dav", "unreadable sharing list") from exc
    return [
        ace
        for ace in root.iter(f"{{{DAV}}}ace")
        if ace.find(f"{{{DAV}}}protected") is None
        and ace.find(f"{{{DAV}}}inherited") is None
    ]


def _ace_href(ace: ET.Element) -> str | None:
    href = ace.find(f"{{{DAV}}}principal/{{{DAV}}}href")
    return (href.text or "") if href is not None else None


def _write_acl(
    http: httpx.Client, url: str, auth: tuple[str, str], aces: list[str]
) -> None:
    body = (
        '<?xml version="1.0" encoding="utf-8"?><D:acl xmlns:D="DAV:">'
        + "".join(aces)
        + "</D:acl>"
    )
    resp = http.request(
        "ACL",
        url,
        auth=auth,
        headers={"Content-Type": "application/xml; charset=utf-8"},
        content=body,
    )
    if resp.status_code == 401:
        raise WrongPassword()
    if resp.status_code not in (200, 204):
        raise StalwartError("dav", f"sharing the calendar: status {resp.status_code}")


def _change_acl(
    base_url: str, owner: str, password: str, other: str, grant: str | None
) -> None:
    """Read the ACL as the owner, drop every entry for `other`, add `grant`
    (an ACE for `other`) if given, and write the list back.

    WebDAV ACL replaces the whole list, so the list is read again right
    before each write, and every entry for anyone else is sent back unchanged.
    """
    url = base_url.rstrip("/") + calendar_path(owner)
    target = principal_path(other)
    auth = (owner.lower(), password)
    try:
        with httpx.Client(timeout=TIMEOUT) as http:
            keep = [
                ET.tostring(ace, encoding="unicode")
                for ace in _read_acl(http, url, auth)
                if not _same_href(_ace_href(ace) or "", target)
            ]
            if grant:
                keep.append(grant)
            _write_acl(http, url, auth, keep)
    except httpx.HTTPError as exc:
        raise StalwartError("connection", str(exc) or type(exc).__name__) from exc


def share_calendar(
    base_url: str, owner: str, password: str, other: str, write: bool
) -> None:
    """Give `other` read (or read and write) access to `owner`'s calendar.

    An earlier entry for `other` is replaced. Raises WrongPassword on 401 and
    StalwartError for anything else that fails.
    """
    privileges = "<D:privilege><D:read/></D:privilege>"
    if write:
        privileges += "<D:privilege><D:write/></D:privilege>"
    grant = (
        f"<D:ace><D:principal><D:href>{escape(principal_path(other))}</D:href></D:principal>"
        f"<D:grant>{privileges}</D:grant></D:ace>"
    )
    _change_acl(base_url, owner, password, other, grant)


def unshare_calendar(base_url: str, owner: str, password: str, other: str) -> None:
    """Remove every entry for `other` from `owner`'s calendar.

    Raises WrongPassword on 401 and StalwartError for anything else that fails.
    """
    _change_acl(base_url, owner, password, other, None)


def calendar_shares(base_url: str, user: str, secret: str, owner: str) -> list[Share]:
    """Who `owner`'s calendar is shared with, read with the admin sign-in.

    Only entries naming a person (/dav/pal/<address>/) are listed.
    """
    url = base_url.rstrip("/") + calendar_path(owner)
    try:
        with httpx.Client(timeout=TIMEOUT) as http:
            aces = _read_acl(http, url, (user, secret))
    except WrongPassword as exc:
        raise StalwartError("dav", "the admin sign-in was refused") from exc
    except httpx.HTTPError as exc:
        raise StalwartError("connection", str(exc) or type(exc).__name__) from exc
    shares: dict[str, Share] = {}
    for ace in aces:
        href = _ace_href(ace)
        if href is None:
            continue
        path = unquote(urlsplit(href.strip()).path or href.strip()).rstrip("/")
        prefix = "/dav/pal/"
        if not path.lower().startswith(prefix):
            continue
        address = path[len(prefix):].lower()
        if not ADDRESS_RE.match(address):
            continue
        grant = ace.find(f"{{{DAV}}}grant")
        can_edit = grant is not None and any(
            grant.find(f"{{{DAV}}}privilege/{{{DAV}}}{name}") is not None
            for name in ("write", "write-content", "all")
        )
        share = shares.setdefault(address, Share(address, False))
        share.can_edit = share.can_edit or can_edit
    return sorted(shares.values(), key=lambda s: s.address)


ADDRESS_RE = re.compile(r"^[a-z0-9._+-]{1,64}@[a-z0-9.-]{1,253}$")


def _check_address(value: str) -> None:
    if not ADDRESS_RE.match(value):
        raise ValueError("address cannot be used in a limit rule")


def _throttle(description: str, per_day: int, match: str) -> dict:
    return {
        "enable": True,
        "description": description,
        "key": {"authenticatedAs": True},
        "match": {"else": match},
        "rate": {"count": int(per_day), "period": DAY_MS},
    }
