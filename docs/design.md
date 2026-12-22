# Family mail: easy self-hosted email on your own domains

Status: approved by John, 2026-12-20, with Resend as the sending service. Changed by John on 2026-12-21 to SMTP2GO, after the spike showed that Resend replaces each message's ID and the sender's own first message drops out of every conversation they start (see the spike findings). Name: Means of Correspondence (John's pick, 2026-12-20), replacing the working name "family mail" used below.

Naming and tone:

- The command is `mocmail` (Claude's call; plain `moc` is already the name of a Qt build tool and of a music player package on Linux).
- The setup page, invite page, emails the system sends and error messages use plain words only. A host fixing a mail problem must not have to read past a joke.
- The README and the project website are hyperbolic and fun, in the revolutionary voice (John, 2026-12-20: his plain-writing rules do not apply to this README). Commands and steps inside them must still be exact and easy to find.
- Artwork: John's poster illustration (a postal worker holding an envelope up against a red flag, with the name in slanted block letters) is saved at `docs/assets/means-of-correspondence-poster.webp`. It is the README and website image. A simplified mark for small sizes is still needed.
- `meansofcorrespondence.org`, `seizethemail.org` and `peoplespost.org` were unregistered on 2026-12-20. `collective.email` and `comrade.email` are taken.

## Why

John wants a way for one person (the host) to give email addresses on custom domains to friends and family, without the host learning how mail servers work. Today that takes either a paid per-person service or days of mail server setup, and mail sent from a small server is often rejected by the large providers.

The project is open source and self-hosted only. There is no paid hosted version.

## Who uses it

- The host: comfortable renting a server, running one command and adding DNS records from a list. Not a mail administrator.
- A person with an address: uses the mail app already on their phone or computer. Never sees a server, DNS or an API key.

## What it is

An existing open source mail server (Stalwart) with a friendly front, installed on a cheap rented server with one command.

- Stalwart stores the mail, receives incoming mail directly, and talks to mail apps (IMAP, SMTP sign-in, calendars and contacts).
- Outgoing mail to other providers goes out through SMTP2GO, so it arrives from a sender the large providers trust.
- A small new web application (the front) gives the host a setup page and gives each person an invite page.
- An existing open source webmail (Roundcube) is included for reading mail in a browser. It has its own hostname (webmail. plus the mail domain's parent by default), so a page shown in webmail cannot use the host's signed-in setup session.

### Member sign-in

The account page and Roundcube keep their own host-only cookies. A successful sign-in on either site starts a pair of member sessions with a one-hour deadline. The host sign-in remains independent. Roundcube checks the pair with the front before serving signed-in pages. Signing out revokes that pair. Changing or resetting a password, disabling a person or removing them revokes all their pairs.

The browser posts a one-use code to the other site. The receiving site requires the configured source origin. Codes expire in 30 seconds and stay out of URLs. When sign-in starts on the account page, the single front process holds the pending mail password in memory until redemption or expiry. Roundcube redeems the code over the private Docker network and runs its normal IMAP login. In the other direction, Roundcube supplies the username from the authenticated mail session and the front looks up the member in Stalwart.

Keep the front on one worker, keep the service network private and keep `/internal/*` blocked at the proxy. The front accepts the internal exchange only from the fixed Roundcube address. Restarting the front discards unfinished handoffs. SQLite keeps only a hash of each link with the account ID and expiry.

### What the host does

1. Rents a small server and points one name at it, for example `mail.ourfamily.com`.
2. Runs one install command. It starts everything with Docker Compose and prints a link to the setup page.
3. On the setup page: sets a host password, pastes the SMTP2GO sign-in and API key, types a domain.
4. The page lists the DNS records for that domain. Each record shows as found or missing, with a Check again button.
5. Adds a person: name and address, plus any extra addresses that should reach the same mailbox. The page returns a one-time invite link to pass on.

The host can also disable a person (sign-in stops, mail is kept and still arrives) and delete a person. Deleting asks the host to type the address, removes the mailbox, and says that the nightly copies still hold it until they rotate out. A domain can be removed only when nobody has an address on it; removing it also removes it from SMTP2GO.

```
Domains     ourfamily.com   ready
            smithclan.org   2 of 5 records found   [Check again]

People      mom@ourfamily.com     active         [Reset password]
            dave@smithclan.org    link not used  [Copy link]
            [Add person]

Sending     41 of 200 emails today (SMTP2GO free plan)
```

### What a person does

1. Opens the invite link and chooses a password. The host never sees it.
2. Sees a page with: a button that sets up iPhone, iPad and Mac Mail in one tap (mail, calendar and contacts), the settings to type into any other mail app, and a link to the webmail.
3. From then on uses only their mail app.

The person can return to that page at any time by signing in with their address and password, for example to set up a second device or change their password. The one-tap setup file does not contain the password; the person types it on the device.

A person who forgets their password asks the host, who sends a new one-time link.

## Goals

- From a fresh server to a working address in under 30 minutes, most of it waiting for DNS.
- Mail from these addresses reaches Gmail, Outlook and iCloud inboxes.
- Works in the standard mail apps on iPhone, Android, Mac and Windows.
- Runs on the smallest common rented server (about $5 a month, 1 to 2 GB of memory). Confirm this in the first spike.
- A family that sends fewer than 1,000 emails a month (and 200 a day) on up to 5 domains pays SMTP2GO nothing.
- The host can back up and restore all mail with documented commands.

## Not in the first version

- A paid hosted service, sign-up or billing.
- Receiving mail through a sending service, and hosting from a home connection. The target is a rented server with port 25 reachable.
- Moving old mail in from Gmail or another provider.
- Shared mailboxes and mailing lists.
- A catch-all address for a whole domain.
- Automatic forwarding of a person's mail to an outside address. A forwarded message keeps the outside sender's address, and SMTP2GO only sends for the host's own domains, so forwards would fail. The option is switched off in Stalwart and Roundcube so nobody sets one. Vacation replies stay available, because they are sent from the person's own address.
- A button that adds DNS records at Cloudflare or another DNS provider.
- A calendar in the browser. Roundcube has none of its own, and no add-on has been checked. Calendars work in calendar apps only.

## What would make it a failure

- Mail is lost. This outranks every feature.
- One person can read or send another person's mail.
- A person's outgoing message fails and they never find out.
- The host has to read mail server documentation to finish setup or to recover from a common problem.
- The front keeps its own copy of domains and people that can disagree with the mail server.

## Constraints

- SMTP2GO's free plan (read 2026-12-21) allows 1,000 emails a month, 200 a day, 5 sender domains and 1 webhook address. Until a sender domain is verified it also limits the account to 25 an hour. Over the daily limit, mail waits in SMTP2GO's queue; over the monthly limit, it is refused. The first paid plan ($15 a month) allows 10,000 a month and has no domain limit; extra mail costs $1.20 per 1,000. Only outgoing mail to other providers counts, because incoming and local mail do not pass through SMTP2GO (confirmed in the spike).
- One SMTP2GO account serves everyone on the server. Abuse by one person can get it suspended for all, so each person has a daily sending limit that the host can change.
- Many rented servers block outgoing port 25. That does not matter here because outgoing mail leaves through SMTP2GO on a sign-in port. Incoming port 25 must be reachable. No outside checking service is used: once a domain's records are found, the setup page asks the host to send a message from another account to a test address and shows when it arrives, or explains what to check when it does not.
- The SMTP2GO sign-in can send as any address on the host's domains, and the API key can add domains. SMTP2GO API keys carry a list of allowed actions; the setup page says which ones it needs and reports a missing one plainly. Both are stored in a file only the services can read, is never shown again after it is pasted, and never reaches a browser.
- SMTP2GO requires every sender domain to be verified and states a strict anti-spam policy. Its help pages call a bounce rate of 0 to 8% good. Its terms and the point at which it restricts an account have not been read yet; that is a spike item. SMTP2GO lets the account owner set a rate limit per SMTP user, but the server uses one SMTP user for everyone, so per-person limits stay in the front. Everything that talks to the sending service sits behind one small part of the front, so another service can replace it. Resend stays a documented alternative for hosts who accept its flaw: it replaces message IDs, so a sender's first message is missing from their own conversations.
- The host's SMTP2GO account may already be used for other things. The front reuses a domain that already exists there, and it only acts on sent mail that went through its own SMTP user from one of its own people. It uses no webhook.
- Stalwart is licensed AGPL. It runs unmodified as its own container. The new code is MIT licensed (Claude's call; John may choose otherwise).

## Approaches considered

1. Keep mail in Resend's stored inboxes and translate for mail apps on request. Rejected: $1 per person per month, slow, and dependent on Resend's request limits.
2. Write a complete mail server in Python. Rejected: the mail app protocols take months to get right and mistakes lose mail.
3. An existing mail server, with incoming mail copied in from Resend by webhook. Considered first because it suits home connections. Rejected for the first version: every incoming email and spam message counts against the Resend plan, Resend deletes received mail after 30 days so the copy step must never fail, and it needs the most new code.
4. An existing mail server that receives directly, with a sending service only for outgoing mail (Resend when chosen, SMTP2GO since 2026-12-21). Chosen by John on 2026-12-20, with a cheap rented server as the target. It costs the least, needs the least new code, and spam filtering sees the real sending server.

## How it works

### Parts

- Stalwart, unmodified, in a container. It is the only place mail, domains, people and passwords live.
- The front, a small Python web application (Claude's call, because John's existing mail code is Python). It serves the setup page and invite pages and calls Stalwart's management API and SMTP2GO's API.
- Roundcube, unmodified, in a container, signed in with the person's own address and password.
- A small store for the front (SQLite): the host's login, unused invite links, settings, linked sign-in hashes and a record of delivery failures already reported. Nothing in it duplicates what Stalwart holds.
- Docker Compose ties them together. The mail hostname serves the setup and personal pages and the mail ports, and the webmail hostname serves Roundcube. Each gets a valid certificate automatically.

### Adding a domain

The front creates the domain in Stalwart and in SMTP2GO, then shows the DNS records: where incoming mail goes (the host's server), the three CNAME records SMTP2GO needs to send for the domain, and a policy record that tells other providers how to treat forgeries. The front checks the public DNS itself and asks SMTP2GO whether it has verified the domain. A domain is ready when incoming and sending both check out. People can be added before that, but the page says mail will not work yet.

### Incoming mail

Other mail servers deliver to Stalwart directly. Stalwart's own spam filter sorts it. If the server is down, senders retry for days, so a short outage delays mail and does not lose it.

### Outgoing mail

A mail app signs in to Stalwart and submits a message. Stalwart only accepts a From address that belongs to the signed-in person (their main address or one of their extra addresses). Stalwart checks only the hidden envelope sender by default; the installer must also turn on Stalwart's documented `from-header` script, which checks the visible From line (the spike showed a forged From line is delivered without it). Mail for another person on the same server is delivered locally. All other mail is passed to SMTP2GO over its SMTP service.

When SMTP2GO refuses a message at once (limit reached, domain not verified), Stalwart returns a failure notice to the sender's mailbox. When the recipient's provider rejects it later, the sender must get a plain failure notice in their mailbox. The spike showed that nobody is told by default. The front asks SMTP2GO for recent sent mail every 5 minutes (`/email/search`, allowed for an ordinary key), finds refused and bounced messages from its own people, and puts a plain notice in the sender's mailbox from `postmaster@`. It records each message it has reported so a repeat check sends nothing twice. Nothing reaches the front from outside, so there is no report for anyone to forge.

### Sending limits

Each person has a daily limit on messages they send (default 50, Claude's call). Stalwart enforces it with one throttle keyed on the signed-in person; it is checked before the recipients are known, so mail to people on the same server counts too. A person over the limit gets a "try again later" refusal in their mail app. The setup page shows today's count against the SMTP2GO plan's allowance.

### Calendars and contacts

Added by John on 2026-12-21. Stalwart already includes calendars and contacts, reached with the same sign-in as mail, so the first version offers them to calendar and contact apps (Apple Calendar, Thunderbird and others). The spike confirmed the server answers calendar requests with nothing installed or switched on.

- The "your mailbox is ready" page tells a person how to add their calendar and contacts.
- The DNS records page lists the records that let an app find the calendar from the email address alone.
- Backups and the restore check cover calendars and contacts.
- Invitations to outside people leave as email through the sending service, so they depend on it leaving the calendar attachment unchanged.
- A person can share their calendar with another person on the server, to view or to edit, from their page. The spike showed Stalwart's sharing works at the protocol level; calendar apps then show the shared calendar.

### Backups

The installer sets up a nightly copy of all mail and settings to a folder on the server, and documents how to send that copy somewhere else and how to restore from it. Restoring onto a fresh server is tried once before release.

### Updates

One documented command updates to the versions the project has tested together. Stalwart and Roundcube versions are pinned.

## Check first (a short throwaway spike before the plan)

The design depends on five things that the documentation suggests but that have not been tried:

1. Stalwart can pass all outside mail to the sending service's SMTP service, and it accepts any From address on a verified domain. Confirmed for Resend and for SMTP2GO.
2. A message sent that way keeps its attachments, inline images and calendar invitations, and conversations thread correctly in both the sender's and the recipient's mail apps, including the sender's own Sent copy. Threading failed with Resend and passed with SMTP2GO (Apple Mail and Gmail). Attachments and calendar invitations arrive intact; a pasted picture arrived as an attachment. Outlook is not tested.
3. A delivery failure reaches the right sender as a notice in their mailbox. Failed: nobody is told by default. Fixed in the design by reading SMTP2GO's sent-mail search.
4. Stalwart, Roundcube and the front run comfortably on a 1 to 2 GB server. Measured: Stalwart 121 MB and Roundcube 56 MB with a 2,000-message mailbox.
5. A handful of ordinary personal messages, including one to a mistyped address, does not get the sending account restricted. One refused message did not restrict the account; a later bounce from a real provider is not tested.

The spike needs a real rented server, a real domain and a sending service account. John supplies these; the builder creates no accounts and buys nothing.

6. Calendars: events, sharing and outside invitations work.

## Left to the builder

- How the one certificate is obtained and shared between the web pages and the mail ports.
- The exact Stalwart settings, spam filter tuning and default mailbox size.
- How daily sending limits are enforced (in Stalwart if it can, otherwise in the front).
- Whether to publish the records that let Thunderbird and Outlook find their settings by themselves.
- The look of the pages, kept plain.
- The nightly copy's format and where it is kept.

## Tests

Following John's rule, the builder writes no tests. Codex writes them afterward against the running system, one for each thing a user must not get wrong:

- Someone signed in as one person cannot read another person's mail or send from another person's address.
- Nobody but the host can open the setup page, add a person or see an invite link, and an invite link works once.
- A delivery failure is reported to the person who sent the message and to nobody else, once.
- A message that SMTP2GO or the recipient's provider rejects produces a failure notice in the sender's mailbox.
- A person over their daily limit is refused, and other people can still send.
- The SMTP2GO sign-in and API key do not appear in any page, response or log.
- Mail restored from the nightly copy onto a fresh server is all there.

Personal websites and the optional builder are designed in [websites-design.md](websites-design.md).
