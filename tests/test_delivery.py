import json
import subprocess
import time
from email.utils import getaddresses
from pathlib import Path

import pytest

from live import (
    A, B, DOMAIN, DOMAINS, expect, html, messages, page,
    send, submit, unique, wait_for,
)

SENDING = "/setup/sending"


@pytest.fixture(scope="module")
def domain(host):
    name = unique() + "." + DOMAIN
    path = DOMAINS + "/" + name
    expect(host.get(path), 404)
    try:
        submit(host, DOMAINS, DOMAINS, domain=name)
        yield name
    finally:
        if page(host, DOMAINS).find(href=path):
            submit(host, path, path + "/remove")
            listing = page(host, DOMAINS)
            assert not listing.find(href=path), f"Domain cleanup failed for {name}"
            for note in listing.select('[role=status]'):
                assert name not in note.text, f'Check sender-domain cleanup for {name}: {note.text}'
        expect(host.get(path), 404)


def test_domain_in_use(host, domain, create):
    path = DOMAINS + "/" + domain
    alias = unique() + "@" + domain
    person = create(extras=alias)
    refusal = submit(host, path, path + "/remove", 400)
    assert alias in html(refusal).select_one('[role=alert]').text, "Wrong reason for refusal"
    assert page(host, DOMAINS).find(href=path), "Domain disappeared"
    assert alias in page(host, person.path).textarea.text, "Person lost their address"


@pytest.fixture(scope="module")
def replacement(host):
    # Missing user name means the front can reject these random, non-secret
    # values locally. Never authenticate to the provider or save a new route.
    form = SENDING + "?replace=1"
    before = page(host, form)
    values = dict(smtp_password=unique(), api_key=unique())
    rejected = submit(host, form, SENDING, 400, smtp_user="", **values)
    return before, rejected, page(host, form), values


def test_sending_secrets(host, replacement):
    before, rejected, after, values = replacement
    for form in (before, html(rejected), after):
        for name in values:
            assert not form.find("input", attrs={"name": name}).get("value"), (
                "Sending form returned credentials"
            )
    responses = [rejected] + [
        expect(host.get(path), 200) for path in (SENDING, SENDING + "?replace=1", "/setup", DOMAINS)
    ]
    for marker in values.values():
        for response in responses:
            assert marker not in response.text and marker not in str(response.headers), (
                "Sending response echoed a private field"
            )
        assert marker not in str(after), "Rejected value persisted"


def refusal():
    event = json.loads(Path(__file__).with_name("smtp2go_refusal.json").read_text())
    # The recorded addresses use example.test; this install's domain replaces it.
    for key in ("sender", "from"):
        event[key] = event[key].replace("@example.test", "@" + DOMAIN)
    assert event["sender"] == event["from"] == A.address, "Unexpected notice destination"
    event.update(email_id=unique(), subject=unique(),
                 date=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    return event


def check_notice(event):
    script = Path(__file__).with_name("replay_notice.py").read_text()
    result = subprocess.run(
        ["docker", "exec", "-i", "mocmail-front-1", "python", "-"],
        input=f"{script}\nrun({event!r})\n", text=True, timeout=90,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    assert result.returncode == 0, "Front could not check the recorded refusal"
    return json.loads(result.stdout)["sent"]


@pytest.fixture
def bounce(replacement):
    # Only SMTP2GO's activity API is faked. Use separate processes so the
    # second check must recognize the refusal from the front's saved state.
    event = refusal()
    tag = event["subject"]
    assert check_notice(event) == 1, "Expected one initial notice"
    first = wait_for(A, tag, seconds=30)
    assert len(first) == 1, "Multiple initial notices"
    assert not messages(B, tag), "Another person received the failure"
    assert check_notice(event) == 0, "Second check sent another notice"
    again = messages(A, tag)
    assert len(again) == 1, "Expected one notice after the next poll"
    assert first[0]["Message-ID"] and again[0]["Message-ID"] == first[0]["Message-ID"], (
        "Notice missing its ID or replaced"
    )
    assert not messages(B, tag), "Later notice reached the wrong person"
    return event, first[0]


def test_rejected_replacement(host, bounce):
    # Only SMTP2GO's activity API is faked to avoid a real bounce.
    event, notice = bounce
    assert page(host, SENDING).find("form", action=SENDING + "/plan"), "Relay no longer saved"
    body = notice.get_content()
    for field in ("subject", "recipient", "smtp_response"):
        assert event[field] in body, "Missing provider refusal"


def test_domain_readiness(host, domain, create, bounce):
    # Only SMTP2GO's activity API is faked to avoid sending mail off site.
    def ready(name):
        path = DOMAINS + "/" + name
        result = html(submit(host, path, path + "/check", 200))
        assert result.find("form", action=path + "/check"), "Domain check unavailable"
        # This heading is the only readiness indicator on the page.
        return result.find("h3", string="Ready") is not None

    assert not ready(domain), "Unconfigured domain marked ready"
    assert ready(DOMAIN), "Working domain not marked ready"
    receiver = create()
    wait_for(receiver, send(B, receiver.address, inbound=True))
    event, notice = bounce
    assert event["recipient"] in notice.get_content(), "Missing failed destination"
    assert event["smtp_response"] in notice.get_content(), "Missing outgoing refusal"


def test_single_failure_notice(bounce):
    # Only SMTP2GO's activity API is faked so we can replay the same refusal.
    event, notice = bounce
    inbox = messages(A, event["subject"], folders=("INBOX",))
    assert len(inbox) == 1 and inbox[0]["Message-ID"] == notice["Message-ID"], (
        "Sender did not receive the notice in Inbox"
    )
    assert [addr for _, addr in getaddresses(notice.get_all("From", []))] == [
        "postmaster@" + DOMAIN
    ], "Unexpected notice sender"


def test_unrelated_sender(httpx_mock):
    # Only the outside SMTP2GO API is mocked. We cannot cause it to return
    # another application's activity for our user on demand. Exercise the
    # real front client with two failures for the same local sender.
    from moc_front.sender import SMTP2GO

    ours = refusal()
    events = [dict(refusal(), username="other-app"), ours]
    httpx_mock.add_response(method="POST", url="https://api.smtp2go.com/v3/activity/search",
                            json={"data": {"events": events}})
    failures = SMTP2GO(unique()).failures_since(int(time.time()) - 600, ours["username"])
    assert [item.email_id for item in failures] == [ours["email_id"]], "Wrong failures selected"


def test_notice_headers(bounce):
    # Only SMTP2GO's activity API is faked to avoid a real bounce.
    event, notice = bounce
    assert notice.get_content_type() == "text/plain", "Notice is not plain text"
    assert len(notice.get_all("To", [])) == 1, "Unexpected destination headers"
    assert [addr for _, addr in getaddresses(notice.get_all("To"))] == [A.address], (
        "Wrong notice recipient"
    )
    assert not any(name in notice for name in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc"))
    body = notice.get_content()
    assert event["smtp_response"] in body.splitlines(), "Missing receiving server reply"
    for value in (event["subject"], event["recipient"], event["smtp_response"]):
        assert value in body, "Missing failure details"
        assert not any(value in str(v) for _, v in notice.items()), "Failure details in headers"
