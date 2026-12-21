"""The arrival test: look for a message with a code in the postmaster mailbox."""

from __future__ import annotations

import imaplib
import secrets
import socket
import ssl
import time
from dataclasses import dataclass

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0, O, 1, I or L
FOLDERS = ["INBOX", "Junk Mail"]
IMAP_SECONDS = 15.0
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


class ArrivalError(Exception):
    """The mailbox could not be read."""


@dataclass
class Arrived:
    at: int
    folder: str


def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(6))


def pack(code: str, made: int) -> str:
    return f"{code}:{made}"


def unpack(value: str | None) -> tuple[str, int] | None:
    if not value or ":" not in value:
        return None
    code, _, made = value.partition(":")
    return (code, int(made)) if made.isdigit() else None


class _Imap(imaplib.IMAP4_SSL):
    """Connect to one name and check the certificate against another."""

    def __init__(self, host: str, port: int, cert_name: str):
        self._cert_name = cert_name
        super().__init__(host, port, ssl_context=ssl.create_default_context(), timeout=IMAP_SECONDS)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self.host, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self._cert_name)


def _since(epoch: int) -> str:
    t = time.gmtime(epoch - 86400)  # one day back covers time zone differences
    return f"{t.tm_mday:02d}-{MONTHS[t.tm_mon - 1]}-{t.tm_year}"


def find(
    host: str, port: int, cert_name: str, user: str, password: str, code: str, made: int
) -> Arrived | None:
    """The first message received at or after `made` whose subject has `code`."""
    try:
        imap = _Imap(host, port, cert_name)
        try:
            imap.login(user, password)
            for folder in FOLDERS:
                typ, _ = imap.select(f'"{folder}"', readonly=True)
                if typ != "OK":
                    continue
                typ, data = imap.search(None, "SINCE", _since(made), "SUBJECT", code)
                if typ != "OK" or not data or not data[0]:
                    continue
                for num in data[0].split():
                    typ, parts = imap.fetch(num, "(INTERNALDATE)")
                    if typ != "OK" or not parts or not parts[0]:
                        continue
                    tup = imaplib.Internaldate2tuple(
                        parts[0] if isinstance(parts[0], bytes) else parts[0][0]
                    )
                    if tup is None:
                        continue
                    at = int(time.mktime(tup))
                    if at >= made - 60:
                        return Arrived(at, folder)
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except (imaplib.IMAP4.error, OSError, ssl.SSLError):
        raise ArrivalError("Could not read the postmaster mailbox.") from None
    return None
