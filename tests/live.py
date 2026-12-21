"""Clients for the live, shared install. All writes use the public forms or mail protocols."""

import imaplib
import os
import re
import secrets
import smtplib
import ssl
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from email.utils import make_msgid
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

# run.sh sets these for the install it runs on (from tests/local.env).
HOST = os.environ.get("MOC_HOST", "mail.example.test")
ORIGIN = "https://" + HOST
DOMAIN = os.environ.get("MOC_DOMAIN", "example.test")
WEBMAIL_HOST = os.environ.get("MOC_WEBMAIL_HOST", "webmail." + DOMAIN)
WEBMAIL_ORIGIN = "https://" + WEBMAIL_HOST
DISPOSABLE = r"moc[0-9a-f]{18}@" + re.escape(DOMAIN)
PEOPLE = "/setup/people"
DOMAINS = "/setup/domains"
TLS = ssl.create_default_context()


def unique():
    return "moc" + secrets.token_hex(9)


@dataclass
class Person:
    address: str
    password: str = field(repr=False, default_factory=lambda: secrets.token_urlsafe(24))
    path: str = ""
    link: str = field(default="", repr=False)

    @property
    def auth(self):
        return self.address, self.password

    def collection(self, kind="cal"):
        return f"/dav/{kind}/{quote(self.address, safe='')}/default/"


A = Person("t8a@" + DOMAIN, os.environ.get("MOC_T8A_PASSWORD", ""))
B = Person("t8b@" + DOMAIN, os.environ.get("MOC_T8B_PASSWORD", ""))


def browser():
    return httpx.Client(base_url=ORIGIN, timeout=90, trust_env=False, follow_redirects=False)


def expect(response, status):
    assert response.status_code == status, (
        f"{response.request.method} expected HTTP {status}, got {response.status_code}"
    )
    return response


def html(response):
    return BeautifulSoup(response.content, "html.parser")


def page(client, path):
    return html(expect(client.get(path), 200))


def submit(client, source, action, status=303, **values):
    form = page(client, source).find("form", action=action)
    assert form is not None, "Form unavailable"
    values["token"] = form.select_one("input[name=token]")["value"]
    return expect(client.post(action, data=values), status)


def sign_in(client, person, status=303):
    submit(client, "/me", "/me/login", status, address=person.address, password=person.password)


def webmail(client, person, status=302):
    root = WEBMAIL_ORIGIN + "/"
    form = page(client, root).select_one("form:has(input[name=_user])")
    fields = {i["name"]: i.get("value", "") for i in form.select("input[type=hidden][name]")}
    fields.update(_user=person.address, _pass=person.password)
    reply = expect(client.post(root + "?_task=login", data=fields), status)
    if status == 302:
        target = urlsplit(urljoin(root, reply.headers["location"]))
        assert (target.scheme == "https" and target.netloc == WEBMAIL_HOST
                and target.path == "/" and parse_qs(target.query).get("_task") == ["mail"]), (
            "No mailbox redirect on the webmail host"
        )
        inbox = page(client, root + "?" + target.query)
        assert not inbox.select_one("input[name=_pass]"), "Webmail still asks for a password"


def invitation(response):
    link = html(response).select_one("#invite-link").get_text(strip=True)
    assert link.startswith(ORIGIN + "/invite/"), "Unexpected invitation origin"
    return urlsplit(link).path


def accept(person, link):
    with browser() as client:
        submit(client, link, link, password=person.password, password2=person.password)
        assert person.address in page(client, "/me").stripped_strings, "Invite opened wrong page"


def find_person(host, address):
    for row in page(host, PEOPLE).select("tbody tr"):
        if next(row.select("td")[1].stripped_strings) == address:
            path = row.a["href"]
            assert re.fullmatch(PEOPLE + "/[a-z0-9]+", path), "Unexpected person link"
            return path


def remove_person(host, person):
    assert re.fullmatch(DISPOSABLE, person.address), "Not disposable"
    path = find_person(host, person.address)
    if path is not None:
        assert not person.path or person.path == path, "Person changed during cleanup"
        submit(host, path, path + "/delete", confirm=person.address)
        assert find_person(host, person.address) is None, f"Cleanup failed for {person.address}"


def send(sender, recipient, tag=None, *, inbound=False):
    if not re.fullmatch(DISPOSABLE, recipient):
        raise ValueError("Non-test recipient")
    tag = tag or unique()
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender.address, recipient, tag
    msg["Message-ID"] = make_msgid(domain=DOMAIN)
    msg.set_content("Local mail delivery check " + tag)
    if inbound:
        with smtplib.SMTP(HOST, 25, timeout=25) as smtp:
            smtp.starttls(context=TLS)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP_SSL(HOST, 465, context=TLS, timeout=25) as smtp:
            smtp.login(*sender.auth)
            smtp.send_message(msg)
    return tag


def mailbox():
    return imaplib.IMAP4_SSL(HOST, 993, ssl_context=TLS, timeout=25)


def messages(person, tag, *, folders=("INBOX", "Junk Mail")):
    found = []
    with mailbox() as box:
        box.login(*person.auth)
        for folder in folders:
            assert box.select(f'"{folder}"', readonly=True)[0] == "OK", "Mailbox unavailable"
            status, ids = box.uid("SEARCH", None, "TEXT", tag)
            assert status == "OK", "Mail search failed"
            for uid in ids[0].split():
                status, data = box.uid("FETCH", uid, "(BODY.PEEK[])")
                assert status == "OK", "Message unavailable"
                found.append(BytesParser(policy=default).parsebytes(data[0][1]))
    return found


def wait_for(person, tag, seconds=60):
    deadline = time.monotonic() + seconds
    while True:
        hits = messages(person, tag)
        if hits:
            return hits
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"No matching mail after {seconds}s"
        time.sleep(min(remaining, 2))


def dav(client, person, method, path, status, **kwargs):
    return expect(client.request(method, path, auth=person.auth, **kwargs), status)


def dav_items(uid):
    event = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//MOC//Mail//EN\r\n"
             f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}\r\n"
             "DTSTART:20320101T100000Z\r\nDTEND:20320101T110000Z\r\n"
             f"SUMMARY:{uid}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    contact = f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:{uid}\r\nFN:{uid}\r\nN:{uid};;;;\r\nEND:VCARD\r\n"
    return [("cal", ".ics", "text/calendar", event), ("card", ".vcf", "text/vcard", contact)]
