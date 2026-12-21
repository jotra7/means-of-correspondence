import imaplib
import os
import plistlib
import secrets
import smtplib
import time
from email.message import EmailMessage
from email.utils import make_msgid

import pytest

from live import (
    A, B, DOMAIN, HOST, PEOPLE, TLS, WEBMAIL_ORIGIN, accept, browser, dav,
    dav_items, expect, invitation, mailbox, messages, page, send, sign_in,
    submit, unique, wait_for, webmail,
)


def test_host_signout(client, create):
    person = create(active=False)
    submit(client, "/setup", "/setup/login", password=os.environ["MOC_HOST_PASSWORD"])
    assert page(client, PEOPLE).find("form", action=PEOPLE), "Host cannot add people"
    assert not page(client, person.path).select_one("#invite-link"), "Invite redisplayed"
    submit(client, "/setup", "/setup/signout")
    for account in (None, A):
        if account:
            sign_in(client, account)
        login = page(client, "/setup")
        assert login.find("form", action="/setup/login"), "Missing host sign-in"
        assert not login.find(href=PEOPLE), "People visible after sign-out"
        for path in (PEOPLE, person.path):
            response = expect(client.get(path), 303)
            assert response.headers["location"] == "/setup", "Missing redirect to setup"
            assert person.link not in response.text, "Invite visible without host sign-in"


def test_invite_lifetime(client, host, create):
    person = create()
    expect(client.get(person.link), 410)

    def fresh(action):
        link = invitation(submit(host, person.path, person.path + action, 200))
        assert page(client, link).find("form", action=link), "New invitation unavailable"
        return link

    first = fresh("/link")
    second = fresh("/link")
    expect(client.get(first), 410)
    submit(host, person.path, person.path + "/disable")
    expect(client.get(second), 410)
    last = fresh("/enable")
    submit(host, person.path, person.path + "/delete", confirm=person.address)
    expect(client.get(last), 410)


def test_disabled_mail(host, create):
    person = create()
    with mailbox() as box, browser() as web:
        box.login(*person.auth)
        webmail(web, person)
        dav(web, person, "PROPFIND", person.collection(), 207, headers={"Depth": "0"})
        sign_in(web, person)
    submit(host, person.path, person.path + "/disable")
    with browser() as web:
        sign_in(web, person, 403)
        dav(web, person, "PROPFIND", person.collection(), 401, headers={"Depth": "0"})
        webmail(web, person, 401)
    with mailbox() as box, pytest.raises(imaplib.IMAP4.error, match="AUTHENTICATIONFAILED"):
        box.login(*person.auth)
    with smtplib.SMTP_SSL(HOST, 465, context=TLS, timeout=25) as smtp:
        with pytest.raises(smtplib.SMTPAuthenticationError) as refusal:
            smtp.login(*person.auth, initial_response_ok=True)
        assert refusal.value.smtp_code == 535, "Unexpected SMTP failure"
    tag = send(B, person.address)
    person.password = secrets.token_urlsafe(24)
    accept(person, invitation(submit(host, person.path, person.path + "/enable", 200)))
    assert wait_for(person, tag)[0]["Subject"] == tag, "Mail lost during disable"


def test_delete_keeps_other_mail(host, create):
    alias = unique() + "@" + DOMAIN
    survivor = create(extras=alias)
    leaving = create()
    old = send(leaving, alias)
    original = wait_for(survivor, old)[0]
    submit(host, leaving.path, leaving.path + "/delete", confirm=leaving.address)
    expect(host.get(leaving.path), 404)
    kept = messages(survivor, old)
    assert len(kept) == 1 and kept[0].as_bytes() == original.as_bytes(), "Old mail changed"
    for address in (survivor.address, alias):
        wait_for(survivor, send(survivor, address))


def test_address_ownership(host, create):
    alias = unique() + "@" + DOMAIN
    owner, other = create(extras=alias), create()
    for address in (owner.address, alias):
        submit(host, other.path, other.path + "/addresses", 400, extras=address.upper())
        tag = send(other, address)
        wait_for(owner, tag)
        assert not messages(other, tag), "Message diverted to another person"


def test_cannot_send_as_another_person():
    tag = unique()

    def submit_as(envelope, header):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = header, B.address, tag
        msg["Message-ID"] = make_msgid(domain=DOMAIN)
        msg.set_content("Local sender ownership check " + tag)
        with smtplib.SMTP_SSL(HOST, 465, context=TLS, timeout=25) as smtp:
            smtp.login(*A.auth)
            try:
                smtp.send_message(msg, from_addr=envelope, to_addrs=[B.address])
            except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as error:
                return type(error), error.smtp_code, error.smtp_error.partition(b" ")[0]

    # Check delivery even if the server accepted one of the submissions.
    envelope = submit_as(B.address, A.address)
    header = submit_as(A.address, B.address)
    time.sleep(5)
    assert not messages(B, tag), "Mail sent as another person reached the recipient"
    assert envelope == (smtplib.SMTPSenderRefused, 501, b"5.5.4"), "Expected sender refusal"
    assert header == (smtplib.SMTPDataError, 550, b"5.7.1"), "Expected From header refusal"


def test_personal_limit(host, create):
    limited, other = create(), create()
    submit(host, limited.path, limited.path + "/limit", limit="1")
    wait_for(other, send(limited, other.address))
    rejected = unique()
    with pytest.raises(smtplib.SMTPSenderRefused) as failure:
        send(limited, other.address, rejected)
    assert failure.value.smtp_code == 452, "Wrong SMTP refusal"
    assert failure.value.smtp_error.startswith(b"4.4.5"), "Unexpected reason for refusal"
    wait_for(limited, send(other, limited.address))
    assert not messages(other, rejected), "Refused message was delivered"


def test_personal_settings(client, create):
    owner, friend = create(), create()
    sign_in(client, owner)
    settings = page(client, "/me")
    assert owner.address in settings.stripped_strings, "Missing own settings"
    assert friend.address not in str(settings), "Another person's settings visible"
    password = secrets.token_urlsafe(24)
    submit(client, "/me", "/me/password", current=owner.password,
           password=password, password2=password)
    owner.password = password
    with browser() as other:
        sign_in(other, friend)
        assert friend.address in page(other, "/me").stripped_strings, "Friend's login changed"
    with browser() as fresh:
        sign_in(fresh, owner)
        submit(fresh, "/me", "/me/share", other=friend.address, level="view", password=password)
        dav(fresh, friend, "PROPFIND", owner.collection(), 207, headers={"Depth": "0"})


def test_calendar_sharing(client, create):
    owner, friend = create(), create()
    uid = unique()
    items = dav_items(uid)
    for kind, suffix, mime, content in items:
        path = owner.collection(kind) + uid + suffix
        dav(client, owner, "PUT", path, 201, content=content, headers={"Content-Type": mime})
        assert uid in dav(client, owner, "GET", path, 200).text, "Owner cannot read new item"

    tag = send(owner, owner.address)
    wait_for(owner, tag)
    sign_in(client, owner)
    for shared in (False, True):
        if shared:
            submit(client, "/me", "/me/share", other=friend.address, level="view",
                   password=owner.password)
            path = owner.collection() + uid + ".ics"
            assert uid in dav(client, friend, "GET", path, 200).text, "Shared event missing"
        assert not messages(friend, tag), "Private mail visible to friend"
        for kind, _, _, _ in items:
            listing = dav(client, friend, "PROPFIND", friend.collection(kind), 207,
                          headers={"Depth": "1"})
            assert uid not in listing.text, "Private item copied to friend's collection"


def test_setup_file(client):
    sign_in(client, A)
    raw = expect(client.get("/me/profile.mobileconfig"), 200).content
    profile = plistlib.loads(raw)
    assert A.address.encode() in raw, "Wrong setup file"
    for person in (A, B):
        assert person.password.encode() not in raw, "Password in setup file"
    for payload in profile["PayloadContent"]:
        for key, value in payload.items():
            if "password" in key.lower():
                assert key == "OutgoingPasswordSameAsIncomingPassword" and value is True, (
                    "Setup file includes a password field"
                )


def test_old_webmail_redirect(client):
    root = WEBMAIL_ORIGIN + "/"
    reply = expect(client.get("/webmail"), 308)
    assert reply.headers["location"] == root, "Old webmail link missed the webmail root"

    # Keep the connection on the mail host. Inspect Location without following it.
    for path, headers in (
        ("/webmail//other.invalid/", {}),
        ("/webmail/%2F%2Fother.invalid/", {}),
        ("/webmail/%252F%252Fother.invalid/", {}),
        ("/webmail", {"Host": "other.invalid"}),
    ):
        reply = client.get(path, headers=headers)
        if 300 <= reply.status_code < 400:
            assert reply.headers["location"].startswith(root), "Redirect left the webmail host"
        else:
            assert 200 <= reply.status_code < 500, "Webmail link caused a server error"


def test_webmail_forwarding(client):
    webmail(client, B)
    settings = WEBMAIL_ORIGIN + "/?_task=settings&_action=plugin.managesieve"
    menu = page(client, settings)
    assert not menu.select_one('a[href*="managesieve-forward"]'), "Forwarding is offered"
    for suffix, selector in (("&_framed=1", 'select[name^="_action_type"]'),
                             ("-vacation", 'select[name="vacation_action"]')):
        form = page(client, settings + suffix)
        actions = {o.get("value") for o in form.select(selector + " option")}
        assert "keep" in actions, "No filter actions available"
        assert not actions.intersection({"redirect", "redirect_copy", "forward", "copy"}), (
            "Filter can forward outside mail"
        )
