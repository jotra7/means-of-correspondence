# How Means of Correspondence works

Means of Correspondence lets one person, the host, give email addresses on custom domains to friends and family. The host does not need to know how mail servers work. Without it, this takes a paid per-person service or days of mail server setup, and mail from a small server is often rejected by the large providers.

The project is open source and self-hosted only. There is no hosted version.

Personal websites and the optional AI builder are described in [How personal websites work](websites-design.md).

## Who uses it

- The host rents a server, runs one command and adds DNS records from a list. The host does not need to be a mail administrator.
- A person with an address uses the mail app already on their phone or computer. They never see a server, DNS or an API key.

## The parts

- Stalwart, an open source mail server, runs unmodified in its own container. It stores the mail and receives incoming mail directly. It talks to mail apps over IMAP and SMTP, and to calendar and contact apps. It is the only place where mail, domains, people and passwords live.
- SMTP2GO sends outgoing mail to other providers, so the mail arrives from a sender that the large providers trust.
- The front is a small Python web application. It serves the setup page for the host and the invite and account pages for each person. It calls the Stalwart management API and the SMTP2GO API.
- Roundcube, an open source webmail, runs unmodified in its own container. A person signs in with their own address and password.
- The front keeps a small SQLite store: the host's login, unused invite links, settings, linked sign-in hashes and a record of delivery failures already reported. Nothing in it copies what Stalwart holds, so the front and the mail server cannot disagree about domains or people.
- Caddy serves the web pages and gets a valid certificate for each hostname.
- Docker Compose runs all of them.

The mail hostname (for example `mail.ourfamily.com`) serves the setup and account pages and the mail ports. Webmail has its own hostname, `webmail.` plus the parent of the mail hostname by default. Because of this, a page shown in webmail cannot use the host's signed-in setup session.

The command is `mocmail`. The name `moc` already belongs to a Qt build tool and to a music player package on Linux.

The front's pages use no JavaScript, except one line on the webmail sign-in page that submits its form. That page also shows a button that does the same thing.

## What the host does

1. Rents a small server and points one name at it, for example `mail.ourfamily.com`.
2. Runs `mocmail install`. It starts everything with Docker Compose and prints a link to the setup page.
3. On the setup page, sets a host password, pastes the SMTP2GO SMTP sign-in and API key, and types a domain.
4. Adds the DNS records the page lists for that domain. Each record shows as found or missing, with a Check again button.
5. Adds a person: a name, an address, and any extra addresses that should reach the same mailbox. The page returns a one-time invite link to pass on.

```
Domains     ourfamily.com   ready
            smithclan.org   2 of 5 records found   [Check again]

People      mom@ourfamily.com     active         [Reset password]
            dave@smithclan.org    link not used  [Copy link]
            [Add person]

Sending     41 of 200 emails today (SMTP2GO free plan)
```

The host can also:

- Disable a person. Their sign-in stops, and their mail is kept and still arrives.
- Delete a person. The host must type the address to confirm. This removes the mailbox. The page says that the nightly backups still hold it until they rotate out.
- Remove a domain, but only when nobody has an address on it. This also removes the domain from SMTP2GO.
- Change the default daily sending limit, and the limit for one person.
- Set how many emails a day the SMTP2GO plan allows, so the page can show today's count against it.
- See addresses the mail server has blocked after repeated failed sign-ins, and unblock one.

## What a person does

1. Opens the invite link and chooses a password. The host never sees it.
2. Sees a page with a button that sets up Mail, Calendar and Contacts on iPhone, iPad and Mac in one tap, the settings to type into any other mail app, and a link to webmail.
3. From then on uses only their mail app.

The person can come back to that page at any time by signing in with their address and password. There they can set up another device, change their password, share a calendar or manage their website. The one-tap setup file does not contain the password. The person types it on the device.

A person who forgets their password asks the host for a new one-time link.

## Signing in to the account page and webmail

The account page and Roundcube each keep their own cookies for their own hostname. A sign-in on either site starts a pair of linked member sessions that last one hour. The host sign-in is separate.

Roundcube checks the pair with the front before it serves a signed-in page. Signing out ends the pair. Changing or resetting a password, disabling a person or deleting them ends all of that person's pairs.

To move between the two sites, the browser posts a one-use code to the other site. Codes expire after 30 seconds and never appear in a URL. The receiving site accepts a code only from the configured source origin.

- From the account page to webmail: the front holds the mail password in memory until Roundcube redeems the code or the code expires. Roundcube redeems the code over the private Docker network and does its normal IMAP sign-in.
- From webmail to the account page: Roundcube supplies the username from its signed-in mail session, and the front looks up the person in Stalwart.

The front accepts these internal calls only from Roundcube's fixed address, and Caddy answers 404 to `/internal/*` from outside. The front runs as a single process, because the pending sign-ins live in its memory. A restart discards any sign-in that is not finished. SQLite keeps only a hash of each link, with the account ID and expiry.

Webmail sign-in attempts are limited to 10 in 15 minutes for each client address.

## Adding a domain

The front creates the domain in Stalwart and in SMTP2GO. If the domain already exists in the host's SMTP2GO account, the front reuses it. The page then lists these DNS records:

- An MX record, so other servers deliver mail for the domain to the host's server.
- The three CNAME records SMTP2GO needs to send for the domain.
- A DMARC record (`v=DMARC1; p=quarantine`), which tells other providers to treat forged mail as junk.
- SRV records for IMAP, mail submission, calendars and contacts, so apps can find the server from the email address alone.

The front checks public DNS itself, and asks SMTP2GO whether it has verified the domain. A domain is ready when incoming mail and sending both check out. The host can add people before that, but the page says that mail will not work yet.

No outside checking service is used. Once a domain's records are found, the setup page asks the host to send a message from another account to a test address with a short code. The page shows when the message arrives, or what to check when it does not.

## Incoming mail

Other mail servers deliver directly to Stalwart, and Stalwart's own spam filter sorts the mail. When the server is down, senders retry for days, so a short outage delays mail and does not lose it.

Incoming port 25 must be reachable. Receiving mail through a relay and hosting from a home connection are not supported.

## Outgoing mail

A mail app signs in to Stalwart and submits a message. Stalwart accepts only a From address that belongs to the signed-in person: their main address or one of their extra addresses. By default Stalwart checks only the hidden envelope sender. The installer also turns on a `from-header` script that checks the visible From line, because a forged From line is otherwise delivered.

Mail for another person on the same server is delivered locally. All other mail goes to SMTP2GO over SMTP, on a submission port. Many rented servers block outgoing port 25, and this does not matter here.

SMTP2GO keeps each message's ID, so conversations thread correctly in the sender's and the recipient's mail apps, including the sender's own Sent copy. Some sending services, Resend for one, replace the ID, and the sender's first message then drops out of every conversation they start. Attachments and calendar invitations pass through unchanged. A picture pasted into the body can arrive as an attachment.

All code that talks to the sending service sits in one small part of the front, so another service could replace SMTP2GO.

## Delivery failures

When SMTP2GO refuses a message at once (a limit is reached, or the domain is not verified), Stalwart puts a failure notice in the sender's mailbox.

A message can also fail later, when the recipient's provider rejects it. By default nobody is told. To fix this, the front asks SMTP2GO for recent sent mail every 5 minutes, through the `/email/search` API call. It finds refused and bounced messages that its own SMTP user sent for its own people. It then puts a plain notice in the sender's mailbox from `postmaster@`. It records each message it reports, so a repeat check sends nothing twice.

Nothing reaches the front from outside for this, so there is no report for anyone to forge. The front uses no SMTP2GO webhook, and it ignores mail in the host's SMTP2GO account that did not go through its own SMTP user. Text from SMTP2GO goes only in the notice body, cleaned and cut short, never in a header.

## Sending limits

One SMTP2GO account serves everyone on the server. Abuse by one person can get it suspended for all, so each person has a daily sending limit. The default is 50 messages a day, and the host can change it.

Stalwart enforces the limit with one throttle keyed on the signed-in person. It is checked before the recipients are known, so mail to people on the same server counts too. A person over the limit gets a "try again later" refusal in their mail app, and other people can still send.

SMTP2GO can rate-limit each SMTP user, but the server uses one SMTP user for everyone, so the per-person limits live in the server.

## Calendars and contacts

Stalwart includes calendars and contacts, with the same sign-in as mail. Calendar and contact apps such as Apple Calendar and Thunderbird can use them.

- The account page tells a person how to add their calendar and contacts.
- The DNS records page lists the SRV records that let an app find the calendar from the email address alone.
- Backups include calendars and contacts.
- Invitations to outside people leave as email through SMTP2GO.
- A person can share their calendar with another person on the server, to view or to edit, from their account page. Calendar apps then show the shared calendar.

Roundcube has no calendar, so calendars work in calendar apps only.

## Forwarding

Automatic forwarding to an outside address is switched off in Stalwart and in Roundcube. A forwarded message keeps the outside sender's address, and SMTP2GO sends only for the host's own domains, so forwards would fail. Vacation replies work, because they are sent from the person's own address.

## Secrets

The SMTP2GO sign-in can send as any address on the host's domains, and the API key can add domains. SMTP2GO API keys carry a list of allowed actions. The setup page says which ones the front needs, and reports a missing one plainly.

Both values are stored in a file that only the services can read. They are never shown again after they are pasted, and they never reach a browser.

## Backups

The installer schedules a daily backup at 03:30 server time. It stops Stalwart, the front and Roundcube, copies all mail, settings, websites and secrets into one archive in a folder on the server, and starts them again. The newest 7 backups are kept. The [host guide](host-guide.md#backups) explains how to copy backups to another machine and how to restore onto a fresh server.

## Updates

`mocmail update` moves to the newest release tag, which holds versions of Stalwart and Roundcube that were tested together. Their versions are pinned.

## Costs and limits

- SMTP2GO's free plan allows 1,000 emails a month, 200 a day, 5 sender domains and 1 webhook address. Until a sender domain is verified, the account is also limited to 25 emails an hour. Over the daily limit, mail waits in SMTP2GO's queue. Over the monthly limit, SMTP2GO refuses it. The first paid plan allows 10,000 emails a month with no domain limit. Check SMTP2GO's pricing page for current numbers.
- Only outgoing mail to other providers counts against the plan. Incoming mail and mail between people on the same server do not pass through SMTP2GO.
- SMTP2GO requires every sender domain to be verified and has a strict anti-spam policy.
- The server runs on the smallest common rented server, about $5 a month with 1 to 2 GB of memory. With a 2,000-message mailbox, Stalwart used 121 MB and Roundcube 56 MB.

## What it does not do

- Import old mail from Gmail or another provider.
- Shared mailboxes and mailing lists.
- A catch-all address for a whole domain.
- Automatic forwarding to an outside address (see Forwarding).
- Add DNS records at Cloudflare or another DNS provider for the host.
- A calendar in the browser.

## Licenses

Stalwart is licensed AGPL and runs unmodified in its own container. The project's own code is MIT licensed.
