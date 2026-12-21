"""Host login, setup code and rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import HTTPException, Request

from .config import MOC_DB
from .store import Store

SETUP_CODE_KEY = "setup_code_hash"
HOST_PASSWORD_KEY = "host_password_hash"
MAX_FAILURES = 10
WINDOW_SECONDS = 15 * 60
MIN_PASSWORD = 12

MSG_WRONG_CODE = "That code is not right."
MSG_RATE_LIMITED = "Too many attempts. Wait 15 minutes."
MSG_WRONG_PASSWORD = "That password is not right."
MSG_MISMATCH = "The two passwords are not the same."
MSG_SHORT = "Use at least 12 characters."
MSG_EXPIRED = "This page expired. Go back and try again."

_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store(MOC_DB)
    return _store


def _scrypt(text: str, salt: bytes) -> str:
    return hashlib.scrypt(text.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_scrypt(password, salt)}"


def _matches(stored: str | None, text: str) -> bool:
    if not stored or ":" not in stored:
        return False
    salt_hex, digest = stored.split(":", 1)
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    return hmac.compare_digest(_scrypt(text, salt).encode(), digest.encode())


def normalize_code(code: str) -> str:
    # Same rule as provision.hash_setup_code, which hashed the stored value.
    return " ".join(code.lower().replace("-", " ").split())


def check_setup_code(code: str) -> bool:
    return _matches(get_store().get(SETUP_CODE_KEY), normalize_code(code))


def check_host_password(password: str) -> bool:
    return _matches(get_store().get(HOST_PASSWORD_KEY), password)


def host_password_exists() -> bool:
    return get_store().get(HOST_PASSWORD_KEY) is not None


def setup_code_exists() -> bool:
    return get_store().get(SETUP_CODE_KEY) is not None


def client_address(request: Request) -> str:
    # uvicorn already replaced request.client with the address in Caddy's
    # X-Forwarded-For, and only trusts that header from Caddy's fixed address.
    return request.client.host if request.client else "unknown"


def reserve_attempt(client: str) -> int | None:
    """Take one of the client's 10 attempts in 15 minutes before checking a
    secret. Returns an id, or None when the client has no attempts left. Keep
    the attempt when the check fails; call release_attempt(id) when it passes.
    """
    return get_store().reserve_attempt(client, WINDOW_SECONDS, MAX_FAILURES)


def release_attempt(attempt_id: int) -> None:
    get_store().release_attempt(attempt_id)


def _host_mark() -> str | None:
    """A value tied to the stored host password, or None when there is none.

    A host session holds this value, so it ends when the password is reset
    (mocmail reset-host-password) or claimed again.
    """
    stored = get_store().get(HOST_PASSWORD_KEY)
    if not stored:
        return None
    return hashlib.sha256(b"host-session:" + stored.encode()).hexdigest()


def start_host_session(request: Request) -> None:
    request.session["host"] = _host_mark()


def is_host(request: Request) -> bool:
    mark, held = _host_mark(), request.session.get("host")
    return bool(mark) and isinstance(held, str) and hmac.compare_digest(mark, held)


def require_host(request: Request) -> None:
    if not is_host(request):
        raise HTTPException(status_code=303, headers={"Location": "/setup"})


def form_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        request.session["csrf"] = token
    return token


def check_form_token(request: Request, submitted: str | None) -> None:
    expected = request.session.get("csrf")
    if not expected or not submitted or not hmac.compare_digest(expected.encode(), submitted.encode()):
        raise HTTPException(status_code=403, detail=MSG_EXPIRED)
