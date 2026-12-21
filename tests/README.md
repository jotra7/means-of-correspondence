# Live mail checks

Run **on the mail server only**, from the checkout matching the deployed front.
Use a trusted checkout and virtual environment. The runner needs Linux, sudo,
Python 3.10 or newer and the host's three single-line password files. Each
file must belong to root with mode 400 or 600.

| File | Sign-in |
| --- | --- |
| /root/mocmail-host-password | Host |
| /root/mocmail-t8a | t8a at the install's domain |
| /root/mocmail-t8b | t8b at the install's domain |

The runner also reads the Stalwart admin sign-in (`STALWART_ADMIN_USER` and
`STALWART_ADMIN_SECRET`) from /opt/mocmail/secrets.env, finds Stalwart's
address on the mail network, and finds the front's database file. It prints
no value.

```sh
"$HOME/moc-venv/bin/python" -m pip install -r tests/requirements.txt
sudo tests/run.sh
```

The runner uses `~/moc-venv` in the invoking user's home. With no arguments
it runs the whole suite. Pass one or more pytest paths relative to the
checkout or to `tests/` to select a subset. For example,
`sudo tests/run.sh test_attacks.py` runs only the attack tests, which send
no outside mail.

To check just sender ownership and old webmail links, run

```sh
sudo tests/run.sh test_people.py::test_cannot_send_as_another_person \
    test_people.py::test_old_webmail_redirect
```

The runner reads the install's hostname and domain from `tests/local.env`,
which is not committed (`.gitignore` lists it). Write it once on the server,
for example:

```sh
printf 'MOC_HOST=mail.example.com\nMOC_DOMAIN=example.com\n' > tests/local.env
```

Webmail defaults to `webmail.` followed by `MOC_DOMAIN`. If this install uses
a different name, add a line such as `MOC_WEBMAIL_HOST=inbox.example.com`.
Use only trusted hostnames of this same install, without a scheme or path.
The runner ignores any inherited webmail hostname. The two existing
addresses are t8a and t8b at that domain. The Python defaults are
mail.example.test, example.test and webmail.example.test.

Run once at a time. Budget a few minutes for the suite, including up to
3 minutes for the attack tests. Each notice normally takes seconds. The
runner waits up to 30 seconds for arrival and immediately repeats the check.
Leave at least 15 minutes between runs because webmail counts successful
sign-ins too, and the attack tests use up this server's sign-in attempts.

## What can go wrong

Each row describes one test and the outcome it checks.

| Task | Risk |
| --- | --- |
| 3 | A stranger keeps guessing a webmail password, through the form or a body-only post, or gets the webmail container blocked for everyone. |
| 3 | A person sends mail using another person's address as the envelope sender or visible From address. |
| 4 | The setup page, people or a private invite remain visible after host sign-out or in a person's browser. |
| 4 | A stranger keeps guessing the host password, or signs in with the right one after 10 wrong guesses. |
| 5 | Replacing the sending account shows a saved password or key, or echoes a rejected value. |
| 5 | An incomplete replacement removes the saved relay or stops failure notices. |
| 6 | The host removes a domain that still receives mail at an extra address. |
| 6 | The host sees an unconfigured domain marked ready, or the working domain fails to receive mail or report an outgoing refusal. |
| 7 | A used, replaced, disabled or deleted invitation still offers password setup. |
| 7 | A disabled person can still sign in or loses mail while disabled. |
| 7 | Deleting a person also erases someone else's old messages or breaks an address. |
| 7 | Giving someone an occupied address diverts the original owner's mail. |
| 7 | One person can exceed their sending limit or exhaust someone else's allowance. |
| 8 | Password and calendar changes on a person's page affect the wrong account. |
| 8 | Mail, events or contacts appear in the wrong person's collections when a calendar is shared. |
| 8 | t8b's private items appear in t8a's own mail, default calendar or contacts, personal page or device setup download. |
| 8 | A downloaded device setup file carries a password. |
| 8 | t8a opens t8b's Inbox, calendar or contacts by asking for them directly over IMAP, CalDAV, CardDAV or host pages. |
| 9 | The sender misses a failure notice, receives duplicates or another person receives it. |
| 9 | A failure from another application on the same sending account is selected for notification. |
| 9 | A receiving server's reply appears in the notice headers or changes its recipients. |
| 10 | An old webmail bookmark breaks or sends someone to a different site. |
| 10 | A person can choose external forwarding in webmail filters or vacation settings. |

## Effects on the live install

The suite sends **no outside mail** and submits no mail to SMTP2GO. It uses
HTTPS, IMAP over TLS on 993, submission over TLS on 465 and incoming SMTP
with STARTTLS on 25. It creates randomly named people and one temporary
subdomain under the install's domain. The host pages still make real SMTP2GO
API requests for account status and sender-domain registration, verification
and removal. Use an account with a spare domain slot. No DNS changes are made.

The sender check signs in as t8a on port 465 and submits two messages to
t8b. It expects `501 5.5.4` for t8b's envelope sender and `550 5.7.1` for
t8b's visible From address with t8a's envelope sender. After five seconds
it searches t8b's Inbox and Junk Mail for the shared random tag. If either
message arrives, the check fails and leaves the message in place.

The old `/webmail` link on the mail host must return a 308 to the webmail
root over HTTPS. The check also tries extra slashes, encoded slashes and
a different Host header. It sends requests only to the mail host and
inspects redirect destinations without following them.

Only disposable people get their passwords, sharing, aliases, disabled
state or daily limits changed. The personal limit form reloads the server's
sending rules. Avoid concurrent host edits. Cleanup deletes the temporary
people, including their mail, contacts, events and invites, before removing
the domain. A failed cleanup is an error. After a hard interruption check
People and Domains for names beginning with `moc` followed by 18 random
hex digits. Normal backup and webmail retention still apply.

There is no real bounce. Only SMTP2GO's `/activity/search` response is
faked. The rejected replacement, domain readiness, single notice and notice
header tests each replay a copy of `smtp2go_refusal.json` with a fresh ID,
subject and UTC date. Each leaves one real postmaster notice in t8a's
mailbox and one reported-failure marker in the front's store, for **four
notices per full run**. The unrelated sender check sends no mail.

The runner feeds `replay_notice.py` to Python in `mocmail-front-1` via
`docker exec -i`. Only inside the container does the replay replace
`SMTP_USER` with the configured Stalwart relay username. Each test runs
the deployed checker twice with the same
refusal, keeping the live poller's saved time. The checker uses the real
Stalwart directory, postmaster SMTP login and front database. Only counts
come back from the container. After each check the runner looks for one
notice for t8a and none for t8b. IMAP reads preserve unread status.

The personal views check adds a message directly to t8b's Inbox, an event
to t8b's default calendar and a contact to t8b's default address book. All
three carry the same random marker. It checks t8a's Inbox and Junk Mail,
default collection listings, and the bodies and headers of both personal
page downloads (`/me` and `/me/profile.mobileconfig`). It leaves the
calendar shared by t8a alone. Cleanup deletes the two new items and uses
IMAP UIDPLUS to remove only the test message from t8b's Inbox.

## Attack tests

The webmail guessing check still targets the old mail-host path. On a
split-host install it encounters the redirect before it can check the
sign-in limit.

`test_attacks.py` runs last. conftest.py moves its tests to the end and
keeps their file order. They run in this order:

1. Cross-person requests. A new marker goes in t8b's Inbox, default calendar
   and default contacts, as in the personal views check. Signed in as t8a,
   the test tries to open, examine and count t8b's Inbox through every
   namespace Stalwart advertises and a few common ones. It searches every
   mailbox t8a can list for the marker. It sends PROPFIND, REPORT and GET
   to t8b's collections and items, and opens host pages with t8a's
   personal session. Cleanup removes the three items.
2. Webmail guessing. Wrong sign-ins for a made-up address alternate between
   the form post and a body-only post to `/webmail/`. The 11th sign-in in
   15 minutes from this server must be refused on both paths.
3. Host guessing. Made-up wrong passwords go to `/setup/login` until the
   11th attempt in 15 minutes is refused. The right password is then also
   refused.

Earlier tests use some of the same attempts. The guessing tests read the
front's database, read only, to learn how many are left, and wait for old
attempts that would expire mid-test. Both check that Stalwart blocked no
address on the mail network (10.213.71.x). Afterwards this server cannot
sign in to `/setup`, `/me`, invitations or webmail for 15 minutes. The host
session the suite opened earlier stays signed in. The suite does not wait
out the 15 minutes to see the limit end.

Failure reports retain the test name, source location and exception type.
Explicit assertions include a safe explanation. Raw responses, request
URLs, protocol error text and local variables are omitted.

## Not covered

- **Task 3.** Reinstalling over mail requires a disposable installation.
  An on-server run cannot establish internet exposure of the management
  service. There is no external port probe. Repeated wrong sign-ins come
  from this server only, not from two independent clients.
- **Task 4.** First claim requires an unclaimed install. The suite
  checks ordinary signed-out and personal navigation, without attempting
  unauthorized admin writes.
- **Task 5.** The runner has no real SMTP2GO secrets. It checks blank
  replacement fields and looks for rejected markers in selected responses.
  It does not inspect production logs, replace saved credentials, or try
  incorrect credentials at the provider. The empty user name exercises
  local rejection. The replay cannot establish that relay credentials work.
- **Task 6.** The two cases are an unconfigured subdomain and the live
  mail domain. The suite does not change DNS or independently switch off
  each direction. The incoming message originates on the server. The
  outgoing check covers refusal reporting. Provider handoff and external
  inbox placement remain untested.
- **Tasks 7 and 8.** Invite expiry is checked by opening old links.
  The account checks cover new sign-ins, normal mailbox and collection
  views, personal pages and an explicitly shared event. They do not check
  session revocation or device installation. Deletion is checked against
  a disposable survivor.
- **Task 9.** Only t8a and t8b are observed, in Inbox and Junk Mail.
  The replay checks duplicate suppression across processes. It does not
  exercise the scheduled interval or live provider activity. The unrelated
  sender test uses the checkout's real client to check which failures reach
  notice selection when the activity reply includes another application's mail.
- **Task 10.** The filter and vacation checks cover webmail controls.
  The install publishes no mail-app filter service. The suite does not
  install forwarding rules or exercise their execution.
- **Task 11.** Full recovery requires a fresh server. Checking the backup
  prerequisite requires a real update. Testing the overwrite refusal would
  put shared mail at risk if confirmation failed. All three need a
  disposable installation.
