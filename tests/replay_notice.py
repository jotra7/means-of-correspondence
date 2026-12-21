"""Run inside the front via stdin. The runner appends run(event)."""

import json
import logging
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from unittest.mock import patch

import httpx

from moc_front import auth, notices, sender


@contextmanager
def activity_reply(event):
    real_request = httpx.HTTPTransport.handle_request
    stalwart = notices.STALWART_URL.rstrip("/") + "/jmap/"
    replayed = False

    def request(transport, req):
        nonlocal replayed
        if str(req.url) == stalwart:
            return real_request(transport, req)
        if req.method != "POST" or str(req.url) != "https://api.smtp2go.com/v3/activity/search":
            raise RuntimeError("Unexpected HTTP destination")
        query = json.loads(req.content)
        if (event["username"] not in query["search_usernames"]
                or event["event"] not in query["event_types"]
                or not query["start_date"] <= event["date"] <= query["end_date"]):
            raise RuntimeError("Refusal outside search")
        replayed = True
        return httpx.Response(200, json={"data": {"events": [event]}})

    with patch.object(httpx.HTTPTransport, "handle_request", request):
        yield
    if not replayed:
        raise RuntimeError("No refusal replayed")


def run(event):
    logging.disable()
    try:
        with redirect_stdout(None), redirect_stderr(None), activity_reply(event):
            st = notices.Stalwart(
                notices.STALWART_URL, notices.STALWART_ADMIN_USER, notices.STALWART_ADMIN_SECRET
            )
            event["username"] = st.relay_user(sender.ROUTE_NAME)
            if not event["username"]:
                raise RuntimeError("No relay user configured")
            # Keep the live poller's saved time. Advancing it after an outage
            # could skip real failures. The search still ends at UTC now.
            last = auth.get_store().get(notices.LAST_CHECK_SETTING)
            now = int(last) if last else int(time.time()) - notices.FIRST_LOOKBACK_SECONDS
            sent = notices.check_once(now)
    except Exception:
        raise SystemExit(1) from None
    print(json.dumps({"sent": sent}))
