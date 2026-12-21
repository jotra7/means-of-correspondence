"""SMTP2GO client and relay setup.

Stalwart passes mail for outside addresses to SMTP2GO over SMTP. This module
holds the API client (domains, sent mail search, key permissions) and the code
that points Stalwart's outgoing route at SMTP2GO. The SMTP password goes only
to Stalwart. It is never stored in the front.
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from .stalwart import Stalwart, StalwartError

API_URL = "https://api.smtp2go.com/v3"
SMTP_HOST = "mail.smtp2go.com"
SMTP_PORT = 465
ROUTE_NAME = "smtp2go"
TIMEOUT = 20.0
# Endpoints the front calls. SMTP2GO lists a key's allowed endpoints at
# /api_keys/permissions, which any key may call and which changes nothing.
NEEDED_ENDPOINTS = [
    "/domain/add",
    "/domain/view",
    "/domain/verify",
    "/domain/remove",
    "/email/search",
    "/activity/search",
]
PAGE_LIMIT = 1000
MAX_PAGES = 10
# Statuses that mean the message was refused or bounced for good. Activity
# search names these 'hard-bounced' and 'rejected'; the older sent-mail search
# is not documented in full, so the plain spellings are listed too. Any other
# status (a soft bounce or a delay) counts as a failure only when its SMTP
# reply code is 500 or higher (FAILED_CODE), as in is_failure.
FAILED_STATUSES = {
    "bounce",
    "bounced",
    "hard-bounce",
    "hard-bounced",
    "hard_bounce",
    "hard_bounced",
    "hardbounce",
    "hardbounced",
    "refused",
    "reject",
    "rejected",
}
FAILED_CODE = 500
# Event types asked of /activity/search.
# SMTP2GO files a 550 refusal from the receiving side under 'soft-bounced', so
# that type is asked for too; is_failure keeps only replies with code 500+.
ACTIVITY_FAILURES = ["hard-bounced", "rejected", "soft-bounced"]

MSG_BAD_LOGIN = "SMTP2GO did not accept this user name and password"
MSG_BAD_KEY = "SMTP2GO did not accept this API key"
MSG_UNREACHABLE = "Could not reach SMTP2GO. Try again in a few minutes."
MSG_NO_DOMAIN = "SMTP2GO has no sender domain by that name"
MISSING_DOMAIN_PHRASE = "or it doesn't exist"


class SenderError(Exception):
    """An SMTP2GO call failed. `permission` is true when the key may not use
    the endpoint. The text never holds the API key or the SMTP password."""

    def __init__(self, message: str, permission: bool = False):
        super().__init__(message)
        self.permission = permission


@dataclass
class DnsRecord:
    type: str
    name: str
    value: str


@dataclass
class DomainStatus:
    verified: bool
    records: list[DnsRecord] = field(default_factory=list)


@dataclass
class SentFailure:
    email_id: str
    sender: str
    recipient: str
    subject: str
    status: str
    smtp_code: int
    reply: str
    sent_at: int = 0  # Unix time, 0 when SMTP2GO did not say


def is_failure(status: str, smtp_code: int) -> bool:
    """A refusal, a hard bounce, or any reply with a 5xx code. A 4xx delay is not."""
    if smtp_code >= FAILED_CODE:
        return True
    return status.strip().lower() in FAILED_STATUSES


def _epoch(value) -> int:
    """A Unix time from a number or an ISO text, 0 when it cannot be read."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp())


def _code(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


class SMTP2GO:
    def __init__(self, api_key: str):
        self._key = api_key
        self._http = httpx.Client(timeout=TIMEOUT)

    # ---- transport -------------------------------------------------------

    def _post(self, endpoint: str, body: dict | None = None) -> dict:
        """POST to an endpoint and return the reply's `data`."""
        try:
            resp = self._http.post(
                f"{API_URL}{endpoint}",
                json=body or {},
                headers={"X-Smtp2go-Api-Key": self._key},
            )
        except httpx.HTTPError:
            # The exception text can hold the request, so do not pass it on.
            raise SenderError(MSG_UNREACHABLE) from None
        if resp.status_code == 429:
            raise SenderError("SMTP2GO is limiting requests. Try again in a minute.")
        try:
            payload = resp.json()
        except ValueError:
            raise SenderError(f"SMTP2GO answered {resp.status_code}") from None
        data = payload.get("data") if isinstance(payload, dict) else None
        if resp.status_code == 200:
            return data if data is not None else {}
        data = data if isinstance(data, dict) else {}
        code = str(data.get("error_code") or "")
        if code.endswith("ENDPOINT_PERMISSION_DENIED"):
            raise SenderError(f"{endpoint} is not allowed for this key", permission=True)
        if resp.status_code in (401, 403) or code.endswith(("API_KEY_INVALID", "INVALID_API_KEY")):
            raise SenderError(MSG_BAD_KEY)
        text = str(data.get("error") or f"SMTP2GO answered {resp.status_code}")
        if endpoint.startswith("/domain/") and MISSING_DOMAIN_PHRASE in text:
            # SMTP2GO: "An error occurred fetching the sender domain X or it
            # doesn't exist - Code(...)". The code part changes, so match the phrase.
            raise SenderError(MSG_NO_DOMAIN)
        raise SenderError(text)

    # ---- permissions -----------------------------------------------------

    def missing_permissions(self) -> list[str]:
        """Needed endpoints this key may not use. Changes nothing at SMTP2GO."""
        data = self._post("/api_keys/permissions")
        allowed = data if isinstance(data, list) else (data.get("permissions") or [])
        allowed = {str(a).rstrip("/") for a in allowed}
        if "/*" in allowed or "*" in allowed:
            return []
        return [e for e in NEEDED_ENDPOINTS if e not in allowed]

    # ---- sender domains --------------------------------------------------

    def add_domain(self, name: str) -> list[DnsRecord]:
        return _records(self._post("/domain/add", {"domain": name}), name)[1]

    def domain_status(self, name: str) -> DomainStatus:
        verified, records = _records(self._post("/domain/view", {"domain": name}), name)
        return DomainStatus(verified, records)

    def verify_domain(self, name: str) -> DomainStatus:
        verified, records = _records(self._post("/domain/verify", {"domain": name}), name)
        return DomainStatus(verified, records)

    def remove_domain(self, name: str) -> None:
        self._post("/domain/remove", {"domain": name})

    # ---- sent mail -------------------------------------------------------

    def _search(self, smtp_user: str, start: datetime) -> list[dict]:
        """All sent emails for a user since `start`, following continue tokens.

        SMTP2GO allows 20 searches a minute, so the loop stops after MAX_PAGES
        pages and raises a plain error instead of going on.
        """
        body = {
            "username": smtp_user,
            "start_date": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": PAGE_LIMIT,
        }
        rows: list[dict] = []
        for _ in range(MAX_PAGES):
            data = self._post("/email/search", body)
            rows.extend(data.get("emails") or [])
            token = data.get("continue_token")
            if not token:
                return rows
            body = {**body, "continue_token": token}
        raise SenderError("Too many sent emails to count. Try again in a minute.")

    def _activity(self, smtp_user: str, start: datetime, event_types: list[str]) -> list[dict]:
        """Events of the given types for one SMTP user since `start`.

        Uses /activity/search (60 requests a minute), following continue
        tokens. The user filter is also checked on every row, so a reply that
        ignored the filter cannot leak other mail.
        """
        body = {
            "start_date": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "search_usernames": [smtp_user],
            "event_types": event_types,
            "limit": PAGE_LIMIT,
        }
        rows: list[dict] = []
        for _ in range(MAX_PAGES):
            data = self._post("/activity/search", body)
            rows.extend(data.get("events") or [])
            token = data.get("continue_token")
            if not token:
                break
            body = {**body, "continue_token": token}
        else:
            raise SenderError("Too many failed emails to count. Try again in a minute.")
        # Every live row carries `username`; a row without one is dropped.
        return [r for r in rows if str(r.get("username") or "") == smtp_user]

    def failures_since(self, ts: int, smtp_user: str) -> list[SentFailure]:
        rows = self._activity(
            smtp_user, datetime.fromtimestamp(ts, tz=timezone.utc), ACTIVITY_FAILURES
        )
        out: list[SentFailure] = []
        for r in rows:
            status = str(r.get("event") or "")
            reply = str(r.get("smtp_response") or "")
            code = _code(reply[:3]) if reply[:3].isdigit() else 0
            if not is_failure(status, code):
                continue
            out.append(
                SentFailure(
                    email_id=str(r.get("email_id") or ""),
                    sender=str(r.get("sender") or r.get("from") or ""),
                    recipient=str(r.get("recipient") or r.get("to") or ""),
                    subject=str(r.get("subject") or ""),
                    status=status,
                    smtp_code=code,
                    reply=reply,
                    sent_at=_epoch(r.get("date")),
                )
            )
        return out

    def sent_today(self, smtp_user: str) -> int:
        """Messages sent since midnight in the server's time zone."""
        midnight = datetime.now().astimezone().replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return len({r.get("email_id") for r in self._search(smtp_user, midnight)})


def _records(data: dict, name: str) -> tuple[bool, list[DnsRecord]]:
    """Read a domain reply: is the domain verified, and which records are wanted."""
    for item in data.get("domains") or []:
        d = item.get("domain") or {}
        if str(d.get("fulldomain") or "").lower() != name.lower():
            continue
        records: list[DnsRecord] = []
        if d.get("dkim_selector") and d.get("dkim_value"):
            records.append(
                DnsRecord("CNAME", f"{d['dkim_selector']}._domainkey.{name}", d["dkim_value"])
            )
        if d.get("rpath_selector") and d.get("rpath_value"):
            records.append(DnsRecord("CNAME", f"{d['rpath_selector']}.{name}", d["rpath_value"]))
        for t in item.get("trackers") or []:
            if t.get("enabled") and t.get("fulldomain") and t.get("cname_value"):
                records.append(DnsRecord("CNAME", t["fulldomain"], t["cname_value"]))
        verified = bool(d.get("dkim_verified")) and bool(d.get("rpath_verified"))
        return verified, records
    raise SenderError(MSG_NO_DOMAIN)


def check_login(user: str, password: str) -> None:
    """Sign in to SMTP2GO over implicit TLS on 465. Raises SenderError."""
    try:
        with smtplib.SMTP_SSL(
            SMTP_HOST, SMTP_PORT, timeout=TIMEOUT, context=ssl.create_default_context()
        ) as smtp:
            smtp.login(user, password)
    except (smtplib.SMTPAuthenticationError, UnicodeError):
        raise SenderError(MSG_BAD_LOGIN) from None
    except (OSError, smtplib.SMTPException):
        raise SenderError(MSG_UNREACHABLE) from None


class PartlyApplied(Exception):
    """A replace failed after some of its steps. Saving again finishes it."""


MSG_PARTLY = "The mail server took part of this change. Save again to finish."


def configure_relay(stalwart: Stalwart, smtp_user: str, smtp_password: str) -> None:
    """Point Stalwart's outgoing route at SMTP2GO, then reload Stalwart.

    On a first-time setup a failed step undoes the earlier ones and raises
    StalwartError. If the undo fails, or the old rule is unknown, or this is a
    replace, a failed step raises PartlyApplied. Saving
    again repeats every step, so it finishes the job.
    """
    first_time = not stalwart.has_relay(ROUTE_NAME)
    old_else = stalwart.outbound_else()
    try:
        stalwart.set_relay(ROUTE_NAME, SMTP_HOST, SMTP_PORT, smtp_user, smtp_password)
        stalwart.set_outbound_route(ROUTE_NAME)
        stalwart.reload()
    except StalwartError:
        if not first_time or not old_else:
            raise PartlyApplied(MSG_PARTLY) from None
        # Put the old rule back first. Remove the new route only after that
        # worked, so the rule never points at a route that is gone.
        try:
            stalwart.set_outbound_else(old_else)
            stalwart.remove_relay(ROUTE_NAME)
        except StalwartError:
            raise PartlyApplied(MSG_PARTLY) from None
        raise
