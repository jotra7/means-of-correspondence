"""Delivery failure notices.

When SMTP2GO or the far side refuses a message after Stalwart has handed it
over, the sender would never hear about it. Every few minutes this checker
asks SMTP2GO for failures of the front's own SMTP user and sends the sender a
plain notice from the postmaster account.

Text from SMTP2GO (recipient, subject, reply) is untrusted. It goes in the
body only, cleaned and cut short, never in a header.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import socket
import ssl
import time
import unicodedata
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

from . import auth, sender
from .config import (
    MOC_DEFAULT_DOMAIN,
    MOC_HOSTNAME,
    MOC_POSTMASTER_SECRET,
    STALWART_ADMIN_SECRET,
    STALWART_ADMIN_USER,
    STALWART_URL,
)
from .sender import SMTP2GO, SenderError, SentFailure
from .stalwart import Stalwart

log = logging.getLogger("moc_front.notices")

# The same setting the sending page saves (app.API_KEY_SETTING).
API_KEY_SETTING = "smtp2go_api_key"
LAST_CHECK_SETTING = "last_failure_check"
CHECK_SECONDS = 300
OVERLAP_SECONDS = 600
FIRST_LOOKBACK_SECONDS = 3600
FIELD_LIMIT = 300
SMTP_HOST = "stalwart"
SMTP_PORT = 465
SMTP_SECONDS = 20.0
NOT_AVAILABLE = "(not available)"
SUBJECT = "Your message was not delivered"

# Bidirectional controls can reorder the text around them.
_BIDI = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def clean(value: str) -> str:
    """Text from outside, safe for a message body: no control characters,
    line breaks and tabs turned into spaces, cut to FIELD_LIMIT."""
    out = []
    for ch in str(value or ""):
        cat = unicodedata.category(ch)
        if ch in "\r\n\t" or cat in ("Zl", "Zp"):
            out.append(" ")
        elif cat == "Cc" or ch in _BIDI:
            continue
        else:
            out.append(ch)
    return " ".join("".join(out).split())[:FIELD_LIMIT]


def _sent_text(epoch: int) -> str:
    if not epoch:
        return NOT_AVAILABLE
    return datetime.fromtimestamp(epoch).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def notice_text(failure: SentFailure, hostname: str) -> EmailMessage:
    """The notice, without a To header: the caller sets it from the person's
    main address. Nothing from `failure` goes into a header."""
    body = (
        f"Your message to {clean(failure.recipient) or NOT_AVAILABLE} could not be delivered.\n"
        "\n"
        f"Subject: {clean(failure.subject) or NOT_AVAILABLE}\n"
        f"Sent: {_sent_text(failure.sent_at)}\n"
        "\n"
        "The receiving server said:\n"
        f"{clean(failure.reply) or NOT_AVAILABLE}\n"
        "\n"
        "Check the address and send it again. "
        "If the address is right, the problem is on the receiving side.\n"
    )
    msg = EmailMessage()
    msg["From"] = formataddr(("Mail Delivery", f"postmaster@{MOC_DEFAULT_DOMAIN}"))
    msg["Subject"] = SUBJECT
    msg["Message-ID"] = make_msgid(domain=hostname)
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(body)
    return msg


class _Smtp(smtplib.SMTP_SSL):
    """Connect to one name and check the certificate against another."""

    def __init__(self, host: str, port: int, cert_name: str):
        self._cert_name = cert_name
        super().__init__(
            host,
            port,
            local_hostname=cert_name,
            timeout=SMTP_SECONDS,
            context=ssl.create_default_context(),
        )

    def _get_socket(self, host, port, timeout):
        raw = socket.create_connection((host, port), timeout)
        return self.context.wrap_socket(raw, server_hostname=self._cert_name)


def _send(msg: EmailMessage, to_address: str) -> None:
    """Send as postmaster to the mail server. The password comes from the
    environment on every call, so nothing is cached across a reconfigure."""
    user = f"postmaster@{MOC_DEFAULT_DOMAIN}"
    with _Smtp(SMTP_HOST, SMTP_PORT, MOC_HOSTNAME) as smtp:
        smtp.login(user, MOC_POSTMASTER_SECRET)
        smtp.send_message(msg, from_addr=user, to_addrs=[to_address])


def _marker(failure: SentFailure) -> str:
    return f"{failure.email_id}:{failure.recipient.strip().lower()}"


def check_once(now: int) -> int:
    """One check. Returns the number of notices sent.

    Does nothing, quietly, when no SMTP2GO key or route is saved. Raises when
    SMTP2GO, the mail server or sending fails, so `last_failure_check` stays
    where it was. Failures already reported stay reported.
    """
    store = auth.get_store()
    key = store.get(API_KEY_SETTING)
    if not key:
        return 0
    st = Stalwart(STALWART_URL, STALWART_ADMIN_USER, STALWART_ADMIN_SECRET)
    smtp_user = st.relay_user(sender.ROUTE_NAME)
    if not smtp_user:
        return 0
    last = store.get(LAST_CHECK_SETTING)
    last_ts = int(last) if last and last.isdigit() else now - FIRST_LOOKBACK_SECONDS
    failures = SMTP2GO(key).failures_since(last_ts - OVERLAP_SECONDS, smtp_user)
    sent = 0
    for failure in failures:
        if not failure.email_id:
            continue  # no stable identifier, so it cannot be reported once
        marker = _marker(failure)
        if store.was_reported(marker):
            continue
        person = st.find_by_address(parseaddr(failure.sender)[1])
        if person is not None:
            msg = notice_text(failure, MOC_HOSTNAME)
            msg["To"] = person.address
            try:
                _send(msg, person.address)
                sent += 1
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError) as exc:
                # Stalwart refused this one mailbox (full, gone). Retrying
                # cannot help and would block the failures after it. A
                # connection or login error is not caught: the cycle retries.
                if isinstance(exc, smtplib.SMTPDataError) and exc.smtp_code < 500:
                    raise
                log.warning("A failure notice was refused: %s", type(exc).__name__)
        # A failure from any other sender is marked and ignored.
        store.mark_reported(marker)
    store.set(LAST_CHECK_SETTING, str(now))
    return sent


async def run_forever() -> None:
    """Check every CHECK_SECONDS. A bad cycle is logged and the next one goes on."""
    while True:
        try:
            sent = await asyncio.to_thread(check_once, int(time.time()))
            if sent:
                log.info("Sent %d delivery failure notice(s).", sent)
        except asyncio.CancelledError:
            raise
        except SenderError as exc:
            log.warning("Delivery failure check failed: %s", exc)
        except Exception as exc:  # the text can hold a request, so name the type only
            log.warning("Delivery failure check failed: %s", type(exc).__name__)
        await asyncio.sleep(CHECK_SECONDS)
