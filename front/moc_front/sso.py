"""One-use sign-in handoffs between the member site and webmail.

Only the single front process holds a pending IMAP login. The browser carries
a random code, never the password. A restart cancels unfinished handoffs.
"""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from . import auth
from .config import MOC_WEBMAIL_HOSTNAME

WEBMAIL_ADDRESS = "10.213.71.4"
CADDY_ADDRESS = "10.213.71.2"
WEBMAIL = f"https://{MOC_WEBMAIL_HOSTNAME}"
LIFETIME = 60 * 60
HANDOFF_SECONDS = 30


@dataclass(frozen=True)
class Handoff:
    address: str
    person_id: str
    link: str = field(repr=False)
    # Set only for the direction that needs a fresh IMAP login.
    password: str | None = field(default=None, repr=False)
    expires: float = field(default_factory=lambda: time.monotonic() + HANDOFF_SECONDS)


_pending: dict[str, Handoff] = {}
_lock = threading.Lock()


def issue(handoff: Handoff) -> str:
    code = secrets.token_urlsafe(32)
    with _lock:
        _pending[code] = handoff
    return code


async def discard_expired() -> None:
    while True:
        await asyncio.sleep(1)
        with _lock:
            now = time.monotonic()
            for code in [k for k, v in _pending.items() if v.expires <= now]:
                del _pending[code]


def take(code: str, *, for_webmail: bool) -> Handoff:
    with _lock:
        item = _pending.pop(code, None)
    if (item is None or item.expires <= time.monotonic()
            or (item.password is not None) != for_webmail
            or not auth.get_store().link_active(item.link, item.person_id)):
        raise HTTPException(403, "Sign-in expired. Please sign in again.")
    return item


def check_peer(request: Request) -> None:
    # Caddy blocks /internal/* and only the Roundcube container has this IP.
    if not request.client or request.client.host != WEBMAIL_ADDRESS:
        raise HTTPException(404, "Not found.")


def check_caddy(request: Request) -> None:
    # Caddy asks before it gets a certificate for a site name. Caddy has a
    # fixed address (compose.yaml) and the route is never passed on from outside.
    if not request.client or request.client.host != CADDY_ADDRESS:
        raise HTTPException(404, "Not found.")


def response(**values) -> JSONResponse:
    return JSONResponse(values, headers={"Cache-Control": "no-store"})
