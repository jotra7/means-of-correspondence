"""Attacks on the live install, run last (see conftest.py).

One person asks directly for another person's mail, calendar and contacts.
A stranger keeps guessing the host password, then a webmail password.
The guessing tests leave this server unable to sign in to /setup, /me and
webmail for 15 minutes.
"""

import imaplib
import os
import re
import secrets
import sqlite3
import time
from contextlib import ExitStack, closing
from email.message import EmailMessage
from urllib.parse import quote, unquote, urlsplit

import httpx

from live import (
    A, B, DOMAIN, PEOPLE, browser, dav, dav_items, expect, find_person, html,
    mailbox, page, sign_in, unique, wait_for, WEBMAIL_ORIGIN,
)
from test_isolation import check_response, remove_item, remove_message

LIMIT = 10
WINDOW = 15 * 60
# A test needs at most this long to use up the limit. Older attempts that
# would expire inside it are waited out first, so the count holds still.
SETTLE = 180
HOST_LIMITED = "Too many attempts. Wait 15 minutes."
WEBMAIL_LIMITED = "Too many sign-in attempts. Try again in a few minutes."
MAIL_NETWORK = "10.213.71."
# Webmail has its own hostname; the old /webmail path on the mail hostname
# only redirects there.
FORM_PATH = WEBMAIL_ORIGIN + "/?_task=login"
BODY_ONLY_PATH = WEBMAIL_ORIGIN + "/"


def setting(name):
    value = os.environ.get(name)
    assert value, f"{name} missing: use sudo tests/run.sh"
    return value


# ---- what the server holds ------------------------------------------------------


def network_blocks():
    """Addresses inside the mail network on Stalwart's blocked list."""
    reply = httpx.post(
        setting("MOC_STALWART_URL") + "/jmap/",
        auth=(setting("MOC_STALWART_USER"), setting("MOC_STALWART_SECRET")),
        json={
            "using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
            "methodCalls": [["x:BlockedIp/get", {"ids": None}, "0"]],
        },
        timeout=30,
        trust_env=False,
    )
    assert reply.status_code == 200, "Cannot read Stalwart's blocked addresses"
    name, args, _ = reply.json()["methodResponses"][0]
    assert name == "x:BlockedIp/get", "Cannot read Stalwart's blocked addresses"
    return {
        str(b.get("address", "")) for b in args.get("list", [])
        if str(b.get("address", "")).startswith(MAIL_NETWORK)
    }


def counted():
    """Every counted sign-in attempt in the front's database, read only."""
    path = "file:" + quote(setting("MOC_FRONT_DB")) + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True, timeout=15)) as db:
        return db.execute("SELECT rowid, client, at FROM login_failures").fetchall()


def last_attempt():
    return max((rowid for rowid, _, _ in counted()), default=0)


def attempts_left(before, webmail):
    """Call after one wrong sign-in. Returns how many more this client gets.

    Earlier tests in the run also used up attempts, so the count does not
    start at zero. The one new row since `before` names this client.
    """
    mine = [row for row in counted()
            if row[0] > before and row[1].startswith("webmail:") == webmail]
    assert len(mine) == 1, "The first wrong sign-in was not counted exactly once"
    client = mine[0][1]
    expiring = [at for _, key, at in counted()
                if key == client and at < time.time() - WINDOW + SETTLE]
    if expiring:
        time.sleep(max(0, max(expiring) + WINDOW + 2 - time.time()))
    since = time.time() - WINDOW
    used = sum(1 for _, key, at in counted() if key == client and at >= since)
    assert 1 <= used <= LIMIT, "This client's attempts are past the limit"
    return LIMIT - used


# ---- one person asks for another's things ----------------------------------------


def plant(cleanup, owner, tag):
    """Put one marked message, event and contact in t8b's own collections."""
    message = EmailMessage()
    message["From"] = message["To"] = B.address
    message["Message-ID"] = f"<{tag}@{DOMAIN}>"
    message["Subject"] = tag
    message.set_content(tag)
    with mailbox() as box:
        box.login(*B.auth)
        status, caps = box.capability()
        assert status == "OK" and b"UIDPLUS" in caps[0].split(), "Need selective cleanup"
        cleanup.callback(remove_message, tag, message["Message-ID"])
        assert box.append("INBOX", None, None, message.as_bytes())[0] == "OK", (
            "Cannot add private mail"
        )
    assert len(wait_for(B, tag)) == 1, "Owner cannot find the test message"
    for kind, suffix, mime, data in dav_items(tag):
        path = B.collection(kind) + tag + suffix
        cleanup.callback(remove_item, owner, path, tag)
        dav(owner, B, "PUT", path, 201, content=data,
            headers={"Content-Type": mime, "If-None-Match": "*"})
        assert tag in dav(owner, B, "GET", path, 200).text, "Owner cannot read item"


def quoted(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def namespaces(box):
    """(prefix, delimiter) for every namespace the server advertises."""
    status, data = box.namespace()
    assert status == "OK", "NAMESPACE failed"
    text = b" ".join(d for d in data if isinstance(d, bytes))
    pairs = re.findall(rb'\("((?:[^"\\]|\\.)*)"\s+(?:"((?:[^"\\]|\\.)*)"|NIL)', text)
    return {(p.decode(), d.decode()) for p, d in pairs}


def mailboxes(box, pattern):
    """(flags, name) for each mailbox LIST shows for the pattern."""
    status, data = box.list('""', quoted(pattern))
    assert status == "OK", "LIST failed"
    found = []
    for item in data:
        if not item:  # No match, or the end of a literal.
            continue
        line, name = (item[0], item[1]) if isinstance(item, tuple) else (item, None)
        match = re.match(rb'\((.*?)\) (?:"(?:[^"\\]|\\.)*"|NIL)(?: (.*))?$', line)
        assert match, "Unreadable LIST line"
        flags, rest = match.groups()
        if name is None:
            name = rest.strip()
            if name.startswith(b'"'):
                name = re.sub(rb'\\(.)', rb'\1', name[1:-1])
        found.append((flags, name.decode("utf-8", "replace")))
    return found


def refused_dav(response, collection):
    """A refusal, or a listing with nothing inside the collection."""
    if response.status_code in (403, 404):
        return True
    if response.status_code != 207:
        return False
    base = unquote(collection).rstrip("/") + "/"
    for href in re.findall(rb"<(?:[\w-]+:)?href>([^<]*)</", response.content):
        path = unquote(urlsplit(href.decode().strip()).path)
        if path.startswith(base) and path != base:
            return False
    return True


QUERIES = {
    "cal": ('<?xml version="1.0" encoding="utf-8"?>'
            '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
            '<D:prop><D:getetag/><C:calendar-data/></D:prop>'
            '<C:filter><C:comp-filter name="VCALENDAR"/></C:filter></C:calendar-query>'),
    "card": ('<?xml version="1.0" encoding="utf-8"?>'
             '<C:addressbook-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">'
             '<D:prop><D:getetag/><C:address-data/></D:prop></C:addressbook-query>'),
}


def test_one_person_cannot_open_anothers_private_things(client, host):
    # What a family member gets wrong without this test: someone in the family
    # reads another member's private mail, calendar or contacts by asking for
    # them directly.
    tag = unique()
    with browser() as owner, browser() as other, ExitStack() as cleanup:
        plant(cleanup, owner, tag)

        with mailbox() as box:
            box.login(*A.auth)
            spaces = namespaces(box) | {
                ("Shared Folders", "/"), ("Other Users", "/"), ("user", "/"),
                ("#shared", "/"), ("~", ""),
            }
            names = {}
            nobody = unique()
            for prefix, delimiter in spaces:
                base = prefix.rstrip(delimiter) if delimiter else prefix
                if not base:
                    continue
                for who in (B.address, B.address.split("@")[0]):
                    for name in (f"{base}{delimiter}{who}",
                                 f"{base}{delimiter}{who}{delimiter or '/'}INBOX"):
                        names[name] = name.replace(who, nobody)
            for name, made_up in sorted(names.items()):
                for readonly in (False, True):
                    try:
                        status, data = box.select(quoted(name), readonly=readonly)
                    except imaplib.IMAP4.error:
                        status, data = "BAD", []
                    assert status != "OK", "SELECT or EXAMINE opened another person's mailbox"
                    check_imap(data, tag)
                # Stalwart answers STATUS for any name under Shared Folders,
                # even an account that does not exist, with the same empty
                # counts. Such an answer says nothing about t8b, whose Inbox
                # holds the marker message.
                status, counts = mailbox_status(box, name)
                assert status != "OK" or counts == mailbox_status(box, made_up)[1], (
                    "STATUS counted another person's mailbox"
                )

            visible = set()
            patterns = {"*"} | {
                (p.rstrip(d) + d if d else p) + "*" for p, d in spaces if p.rstrip(d)
            }
            for pattern in sorted(patterns):
                visible.update(mailboxes(box, pattern))
            assert not [n for _, n in visible if "t8b" in n.lower()], (
                "LIST shows another person's folders"
            )
            # Whatever t8a can open, the marker is in none of it.
            for flags, name in sorted(visible):
                if b"\\noselect" in flags.lower() or b"\\nonexistent" in flags.lower():
                    continue
                assert box.select(quoted(name), readonly=True)[0] == "OK", (
                    "Listed mailbox cannot be opened"
                )
                status, hits = box.uid("SEARCH", None, "TEXT", tag)
                assert status == "OK" and hits == [b""], "Another person's message is visible"

        for kind, suffix, _, _ in dav_items(tag):
            item = B.collection(kind) + tag + suffix
            for collection in (B.collection(kind), B.collection(kind).replace("%40", "@")):
                listing = other.request("PROPFIND", collection, auth=A.auth,
                                        headers={"Depth": "1"})
                assert refused_dav(listing, collection), "PROPFIND lists another person's items"
                check_response(listing, tag)
                query = other.request("REPORT", collection, auth=A.auth, content=QUERIES[kind],
                                      headers={"Depth": "1",
                                               "Content-Type": "application/xml; charset=utf-8"})
                assert refused_dav(query, collection), "REPORT returns another person's items"
                check_response(query, tag)
            for path in (item, item.replace("%40", "@")):
                reply = other.get(path, auth=A.auth)
                assert reply.status_code in (403, 404), "GET opens another person's item"
                check_response(reply, tag)

        person = find_person(host, B.address)
        assert person, "t8b missing from People"
        sign_in(client, A)
        for path in ("/me", "/me/profile.mobileconfig"):
            check_response(expect(client.get(path), 200), tag)
        for path in (person, PEOPLE, "/setup/sending", "/setup/domains"):
            reply = expect(client.get(path), 303)
            assert reply.headers["location"] == "/setup", "A person reached a host page"
            check_response(reply, tag, B.address)
        setup = expect(client.get("/setup"), 200)
        assert html(setup).find("form", action="/setup/login"), "A person reached the setup page"
        check_response(setup, tag, B.address)


def mailbox_status(box, name):
    """STATUS result and the counts in the reply, without the mailbox name."""
    try:
        status, data = box.status(quoted(name), "(MESSAGES UNSEEN UIDNEXT)")
    except imaplib.IMAP4.error:
        return "BAD", b""
    reply = b" ".join(d for d in data if isinstance(d, bytes))
    match = re.search(rb"\(([^()]*)\)\s*$", reply)
    return status, match.group(1) if match else reply


def check_imap(data, tag):
    for part in data or []:
        for chunk in part if isinstance(part, tuple) else (part,):
            if isinstance(chunk, bytes):
                assert tag.encode() not in chunk, "Private item in an IMAP reply"


# ---- a stranger guesses webmail passwords ----------------------------------------------


def webmail_guess(client, address, path):
    form = page(client, BODY_ONLY_PATH).select_one("form:has(input[name=_user])")
    assert form is not None, "Webmail sign-in form unavailable"
    fields = {i["name"]: i.get("value", "") for i in form.select("input[type=hidden][name]")}
    assert fields.get("_task") == "login" and fields.get("_action") == "login", (
        "Webmail form no longer carries its task in the body"
    )
    fields.update(_user=address, _pass="wrong-" + secrets.token_urlsafe(18))
    return client.post(path, data=fields)


def webmail_checked(reply):
    """The password was checked and refused: the ordinary wrong-password answer."""
    return reply.status_code == 401 and WEBMAIL_LIMITED not in reply.text


def webmail_limited(reply):
    return (WEBMAIL_LIMITED in reply.text
            and "_task=mail" not in reply.headers.get("location", ""))


def test_stranger_cannot_keep_guessing_webmail_passwords():
    # What a family member gets wrong without this test: a stranger keeps
    # guessing their password in webmail until one works, including by
    # posting the sign-in without the address webmail's own form uses.
    blocked = network_blocks()
    address = unique() + "@" + DOMAIN
    with browser() as client:
        before = last_attempt()
        first = webmail_guess(client, address, FORM_PATH)
        assert webmail_checked(first), (
            "Webmail refused this server before its first guess; wait 15 minutes"
        )
        left = attempts_left(before, webmail=True)
        assert left >= 1, "Too few webmail attempts left to check both paths; wait 15 minutes"
        # Alternate the paths, body-only first. If one path is not counted,
        # the refusal comes late.
        paths = [BODY_ONLY_PATH, FORM_PATH]
        for n in range(left):
            reply = webmail_guess(client, address, paths[n % 2])
            assert webmail_checked(reply), "Webmail refused a guess before the 10th"
        for path in paths:
            reply = webmail_guess(client, address, path)
            assert webmail_limited(reply), (
                "Webmail checked a guess after 10 in 15 minutes"
                + (" (body-only path)" if path == BODY_ONLY_PATH else " (form path)")
            )
    assert not network_blocks() - blocked, "Stalwart blocked an address inside the mail network"


# ---- a stranger guesses the host password ----------------------------------------------


def test_stranger_cannot_keep_guessing_the_host_password():
    # What a family member gets wrong without this test: a stranger keeps
    # guessing the host password until one works and takes over everyone's
    # mail.
    blocked = network_blocks()
    real = setting("MOC_HOST_PASSWORD")
    with browser() as client:
        form = page(client, "/setup").find("form", action="/setup/login")
        assert form is not None, "Host sign-in form unavailable"
        token = form.select_one("input[name=token]")["value"]

        def attempt(password):
            return client.post("/setup/login", data={"password": password, "token": token})

        def guess():
            wrong = "wrong-" + secrets.token_urlsafe(18)
            assert wrong != real, "Made-up password matched"
            return attempt(wrong)

        def checked(reply):
            return reply.status_code == 403 and HOST_LIMITED not in reply.text

        before = last_attempt()
        assert checked(guess()), "Host sign-in refused this server before its first guess"
        for _ in range(attempts_left(before, webmail=False)):
            assert checked(guess()), "Host sign-in refused a guess before the 10th"
        refused = guess()
        assert refused.status_code == 429 and HOST_LIMITED in refused.text, (
            "Host sign-in checked a guess after 10 in 15 minutes"
        )
        right = attempt(real)
        assert right.status_code == 429 and HOST_LIMITED in right.text, (
            "The right host password was accepted after 10 wrong guesses"
        )
        assert client.get(PEOPLE).status_code == 303, "Signed in as host after 10 wrong guesses"
    assert not network_blocks() - blocked, "Stalwart blocked an address inside the mail network"
