from contextlib import ExitStack
from email.message import EmailMessage

from live import (
    A, B, DOMAIN, browser, dav, dav_items, expect, html, mailbox, messages,
    sign_in, unique, wait_for,
)


def remove_message(tag, message_id):
    # Never expunge the whole inbox, even if another message is marked deleted.
    with mailbox() as box:
        box.login(*B.auth)
        assert box.select("INBOX")[0] == "OK", "Cannot open inbox for cleanup"
        status, hits = box.uid("SEARCH", None, "SUBJECT", tag)
        assert status == "OK" and hits[0].isdigit(), "Cannot identify one test message"
        uid = hits[0]
        status, data = box.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        assert status == "OK" and message_id.encode() in data[0][1], "Unexpected message ID"
        status, _ = box.uid("STORE", uid, "+FLAGS.SILENT", r"(\Deleted)")
        assert status == "OK", "Cannot mark test message for deletion"
        assert box.uid("EXPUNGE", uid)[0] == "OK", "Cannot remove test message"
        status, hits = box.uid("SEARCH", None, "UID", uid)
        assert status == "OK" and hits == [b""], "Test message still in inbox"


def remove_item(owner, path, tag):
    response = owner.get(path, auth=B.auth)
    if response.status_code == 404:  # The PUT may never have reached the server.
        return
    assert tag in expect(response, 200).text, "Cannot identify test item for cleanup"
    dav(owner, B, "DELETE", path, 204)


def check_response(response, *markers):
    for marker in markers:
        assert marker.encode() not in response.content, "Private item in response body"
        assert all(marker.encode() not in value for _, value in response.headers.raw), (
            "Private item in response headers"
        )


def test_private_items_in_personal_views(client):
    tag = unique()
    message = EmailMessage()
    message["From"] = message["To"] = B.address
    message["Message-ID"] = f"<{tag}@{DOMAIN}>"
    message["Subject"] = tag
    message.set_content(tag)

    with browser() as owner, ExitStack() as cleanup:
        with mailbox() as box:
            box.login(*B.auth)
            status, caps = box.capability()
            assert status == "OK" and b"UIDPLUS" in caps[0].split(), "Need selective cleanup"
            cleanup.callback(remove_message, tag, message["Message-ID"])
            assert box.append("INBOX", None, None, message.as_bytes())[0] == "OK", (
                "Cannot add private mail"
            )
        found = wait_for(B, tag)
        assert len(found) == 1 and found[0]["Message-ID"] == message["Message-ID"], (
            "Owner cannot read the test message"
        )

        for kind, suffix, mime, data in dav_items(tag):
            path = B.collection(kind) + tag + suffix
            cleanup.callback(remove_item, owner, path, tag)
            dav(owner, B, "PUT", path, 201, content=data,
                headers={"Content-Type": mime, "If-None-Match": "*"})
            assert tag in dav(owner, B, "GET", path, 200).text, "Owner cannot read item"
            listing = dav(owner, B, "PROPFIND", B.collection(kind), 207, headers={"Depth": "1"})
            assert tag in listing.text, "Owner's listing does not show the marker"

        assert not messages(A, tag), "Private message in another person's mail"
        for kind in ("cal", "card"):
            listing = dav(client, A, "PROPFIND", A.collection(kind), 207, headers={"Depth": "1"})
            check_response(listing, tag)

        sign_in(client, A)
        settings = expect(client.get("/me"), 200)
        profile = expect(client.get("/me/profile.mobileconfig"), 200)
        assert A.address in html(settings).stripped_strings, "Missing own settings"
        assert A.address.encode() in profile.content, "Missing own device settings"
        # A shares a calendar with B, so /me can list B's address.
        check_response(settings, tag)
        check_response(profile, tag, B.address)
