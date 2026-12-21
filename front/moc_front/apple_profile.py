"""iPhone, iPad and Mac setup file.

One unsigned configuration profile with three accounts: mail (IMAP in, SMTP
out), calendars (CalDAV) and contacts (CardDAV). It holds no password, so the
device asks for it. Key names come from Apple's Device Management reference
(payload types com.apple.mail.managed, com.apple.caldav.account and
com.apple.carddav.account).

The identifiers and UUIDs are derived from the hostname and the address, so a
second install of the same person's file replaces the first, and two people
can install their own files on one Mac.
"""

from __future__ import annotations

import plistlib
import uuid

IMAP_PORT = 993
SMTP_PORT = 465
DAV_PORT = 443
NAMESPACE = uuid.UUID("6b1d1a3e-5f0c-4c55-9a43-6d0c2a0e4b71")


def _uuid(hostname: str, address: str, kind: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{hostname}\n{address}\n{kind}")).upper()


def profile(address: str, name: str, hostname: str) -> bytes:
    address = address.lower()
    person_key = _uuid(hostname, address, "person").replace("-", "").lower()
    prefix = f"org.meansofcorrespondence.{hostname}.{person_key}"

    def payload(kind: str, payload_type: str, fields: dict) -> dict:
        return {
            **fields,
            "PayloadType": payload_type,
            "PayloadVersion": 1,
            "PayloadIdentifier": f"{prefix}.{kind}",
            "PayloadUUID": _uuid(hostname, address, kind),
            "PayloadDisplayName": f"{address} {kind}",
        }

    mail = payload(
        "mail",
        "com.apple.mail.managed",
        {
            "EmailAccountDescription": address,
            "EmailAccountName": name or address,
            "EmailAccountType": "EmailTypeIMAP",
            "EmailAddress": address,
            "IncomingMailServerHostName": hostname,
            "IncomingMailServerPortNumber": IMAP_PORT,
            "IncomingMailServerUseSSL": True,
            "IncomingMailServerUsername": address,
            "IncomingMailServerAuthentication": "EmailAuthPassword",
            "OutgoingMailServerHostName": hostname,
            "OutgoingMailServerPortNumber": SMTP_PORT,
            "OutgoingMailServerUseSSL": True,
            "OutgoingMailServerUsername": address,
            "OutgoingMailServerAuthentication": "EmailAuthPassword",
            # The device asks once and uses the same password for sending.
            "OutgoingPasswordSameAsIncomingPassword": True,
        },
    )
    calendar = payload(
        "calendar",
        "com.apple.caldav.account",
        {
            "CalDAVAccountDescription": f"{address} calendar",
            "CalDAVHostName": hostname,
            "CalDAVPort": DAV_PORT,
            "CalDAVUseSSL": True,
            "CalDAVUsername": address,
        },
    )
    contacts = payload(
        "contacts",
        "com.apple.carddav.account",
        {
            "CardDAVAccountDescription": f"{address} contacts",
            "CardDAVHostName": hostname,
            "CardDAVPort": DAV_PORT,
            "CardDAVUseSSL": True,
            "CardDAVUsername": address,
        },
    )
    top = {
        "PayloadContent": [mail, calendar, contacts],
        "PayloadDisplayName": f"Mail, calendar and contacts for {address}",
        "PayloadDescription": f"Sets up {address} on {hostname}.",
        "PayloadIdentifier": prefix,
        "PayloadType": "Configuration",
        "PayloadUUID": _uuid(hostname, address, "profile"),
        "PayloadVersion": 1,
        "PayloadRemovalDisallowed": False,
    }
    return plistlib.dumps(top, fmt=plistlib.FMT_XML)
