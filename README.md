<p align="center">
  <img src="docs/assets/means-of-correspondence-poster.webp" alt="A postal worker raises an envelope before a red flag. Means of Correspondence." width="520">
</p>

> [!IMPORTANT]
> **The revolution is under construction.**
> This project is in early development. The installation commands and features described below represent the intended first release. Please do not entrust us with your mother's email just yet.

# Means of Correspondence 🚩

**Email belongs to the people.**

For too long, the working family has been forced to rent its own name back from Google at seven dollars a head.

Comrade, you own a domain. You can rent a server for the price of a sandwich. The only thing standing between your mother and `mom@yourfamily.com` is forty years of mail server folklore.

**Means of Correspondence** is free, open-source, self-hosted email for friends, families and fellow travelers.

Bring a domain and a cheap server. Run one command. Hand out addresses.

> Workers of the world, reply all.

---

## What you get

- Real mailboxes on your own domains, with as many addresses and aliases as your server can accommodate.
- Support for the mail apps people already use on iPhone, Android, Mac and Windows.
- Calendar and contact synchronization through compatible apps.
- Webmail for anyone with a browser.
- A personal website for each person at `name.yourfamily.com`, with an optional builder that writes it from a conversation.
- A setup page that walks you through DNS, checks your work and tells you what's missing.
- One-time invitations that let people choose their own passwords and configure their devices.
- Outgoing delivery through an established sending service, without having to establish the reputation of your own mail server.
- Nightly backups on the server, and a [documented way](docs/host-guide.md#copy-backups-to-another-machine) to copy them somewhere else and recover onto a new server.

Underneath it all are [Stalwart](https://stalw.art), an excellent open-source mail server, and [Roundcube](https://roundcube.net), an excellent open-source webmail client.

We did not write a mail server. We have families.

## The Thirty-Minute Plan

Most of the thirty minutes is spent waiting for DNS.

### 1. Requisition a server

Rent a small Linux server with a public IP address and 2 GB of memory. Expect to spend around $5 a month.

The following ports must be reachable from the internet.

| Port | Purpose |
|---|---|
| 25 | Receiving mail from other servers |
| 465 | Sending mail from your devices |
| 993 | Reading mail from your devices |
| 80 | Certificates, and a redirect to 443 |
| 443 | Administration, account setup, calendars, contacts and webmail |

Many hosting providers block **outgoing** traffic on port 25. That's fine. Our outgoing mail takes a different route.

**Incoming** port 25 must be available.

### 2. Establish your territory

Pick a hostname for your server, such as `mail.yourfamily.com`. Webmail gets a hostname of its own next to it: `webmail.yourfamily.com`.

Create an A record for each name, pointing at your server's public IP address. Do not add AAAA (IPv6) records for them.

Those are the last DNS records you'll have to figure out yourself.

### 3. Seize the means

Docker and the firewall are your job. Install [Docker Engine](https://docs.docker.com/engine/install/) with its Compose plugin, and open the ports above in your provider's firewall and the server's own.

Then clone this repository into a folder only root can change, and run the installer:

```bash
sudo git clone https://github.com/jotra7/means-of-correspondence.git /opt/means-of-correspondence
cd /opt/means-of-correspondence
sudo ./mocmail install mail.yourfamily.com
```

The installer checks the ports, the DNS records and the firewall, starts the services, gets certificates and schedules the nightly backup. To give webmail a different hostname, add `--webmail <name>` before the mail hostname.

If the server already runs a web server on ports 80 and 443, install with `--behind-proxy` instead. The [host guide](docs/host-guide.md#behind-an-existing-web-server) explains it.

At the end it prints a one-time setup code. Open `https://mail.yourfamily.com/setup`, enter the code and choose a host password.

### 4. Establish diplomatic relations

Create a free [SMTP2GO](https://www.smtp2go.com) account. In it, make an SMTP user and an API key. On the setup page, open Sending and enter the SMTP user name, its password and the API key. The page lists the API endpoints the key must be allowed to use.

SMTP2GO handles outgoing mail to other providers. This saves you the considerable pleasure of convincing Microsoft that your newly rented $5 server is a respectable member of the international community.

The SMTP password goes to the mail server and the API key stays on your server. Neither is displayed again.

### 5. Liberate a domain

Enter your domain. The setup page gives you the DNS records to publish, explains what each one does and checks them as they become available.

| Type | Name | Status |
|---|---|---|
| MX | `yourfamily.com` | 🟢 Found |
| CNAME | `s1._domainkey.yourfamily.com` | 🟡 Missing |

You do not need to know what DKIM or DMARC stand for.

Should you develop an interest in these matters, each record on the page says what it does in one sentence.

### 6. Expand the collective

Add a person and send them their invitation link.

| Person | State |
|---|---|
| `mom@yourfamily.com` | active |
| `dave@smithclan.org` | link not used |

They choose a password, follow the instructions for their device and open their usual mail app.

Apple users can download a configuration profile. Everyone else gets the settings they need, written in ordinary language.

From then on, they use email exactly as they did before, blissfully unaware that a revolution occurred.

## Websites

Every person can have a website at `name.yourfamily.com`. The host adds one DNS record, `*.yourfamily.com`, pointing at the server. Each person then turns their site on from their account page, picks the name, and uploads their own files or starts from a plain page. Nothing goes live until they look at a preview and press Publish, and earlier versions can be put back.

The builder is optional. Paste an OpenRouter key into the setup page and people can describe the site they want ("a page about my garden, in green, with my three photos") and watch the draft change. You pay OpenRouter for what the builder uses, $2 a month per person unless you change it. Without a key, people still upload and publish their own pages.

Sites are static: HTML, CSS, images and fonts, and no scripts. Each person gets 50 MB. Site names are public, because every certificate appears in public logs, so a person chooses a name before anything is requested. Behind another web server, websites need that server to be Caddy. The [host guide](docs/host-guide.md#websites) has the details.

## The Economics of Liberation

Consider a family of eight.

| | Google Workspace Starter | The Collective |
|---|---:|---:|
| Monthly cost | $56 | ~$5 |
| Annual cost | $672 | ~$60 |
| A ninth family member | $7/month | $0 |
| A tenth family member | $7/month | $0 |
| Email aliases | 30 per person | As many as you like |
| Outgoing email | 2,000 a day per person | 1,000 a month for everyone together, about 4 a day each (free sending plan) |
| Storage | 30 GB pooled per person | Whatever you provision |
| Website builder (optional) | Not included | What OpenRouter charges, capped per person by you |
| Technical support | Google | The family member who installed this |
| **Annual savings** | | **~$612** |

The comparison assumes Google's annual commitment pricing, a $5 server and usage within the free sending allowance. Domain registration and external backup storage cost extra. Google Workspace also includes other applications that we have made absolutely no effort to reproduce.

### What about sending costs?

The entire household shares one SMTP2GO account. Its free plan allows 200 emails a day and 1,000 a month. For a family of eight, that is about 4 emails a day per person to the outside world. A family that writes more than that needs a paid plan; see [SMTP2GO's pricing](https://www.smtp2go.com/pricing/).

Incoming mail goes directly to your server. Mail between members of your collective is delivered locally. Neither consumes your sending allowance.

Even with the paid sending plan, adding another family member costs nothing until you need more capacity.

We encourage large families.

## How it works

```mermaid
flowchart TD
    A["Incoming mail"] --> B["Stalwart on your server"]
    B <--> C["Phones and computers"]
    B <--> D["Webmail"]
    B --> E["Outbound sending service"]
    E --> F["Gmail, Outlook, iCloud and everyone else"]
    G["Administration and invitations"] --> B
```

**Receiving mail**

Other mail servers deliver directly to yours. Stalwart handles storage, spam filtering and local delivery. If your server is temporarily unavailable, most sending servers will retry automatically.

**Sending mail**

Your mail app connects to your server. Messages addressed to other members of your collective are delivered locally. Everything else goes through the outbound sending service.

**Delivery failures**

If a message cannot be delivered, the sender receives a notice explaining what happened.

**Administration**

Stalwart is the authoritative source for accounts, addresses, passwords and mailboxes. Means of Correspondence provides a simpler way to manage them.

There is no central Means of Correspondence server. There is no account with us. We have no idea how many of you there are.

## Known shortcomings of the present arrangement

### You still have to administer a server

Someone needs to install updates, monitor storage and make sure backups work.

### You need a suitable internet connection

A rented server with inbound port 25 available is the intended environment. Most residential internet connections are unsuitable.

### Your sending reputation is shared

Everyone on your server uses the same outbound sending account.

If your cousin decides to start a newsletter about cryptocurrency and sends it to 8,000 strangers, the entire household may lose its ability to send mail.

Each person has a configurable daily sending limit. The setup page shows today's sending against your plan and the internet addresses your server has blocked. When a message is refused, its sender gets a notice in their inbox.

### Automatic external forwarding is disabled

Forwarding other people's mail through a service authorized to send only from your own domains creates delivery problems.

Automatic forwarding to outside addresses is disabled. Vacation replies remain available.

### Some things are still on the Five-Year Plan

The first release does not include:

- Importing existing mail from Gmail or other providers. Until then, see [Bring your old mail](#bring-your-old-mail).
- Shared mailboxes.
- Mailing lists.
- Catch-all addresses.
- Automatic configuration of third-party DNS providers.
- A hosted edition.

## Preserve the archives

Your server makes a local backup every night, in `/opt/mocmail/backups`, and keeps the newest seven.

```bash
cd /opt/means-of-correspondence
sudo ./mocmail backup                  # Make a backup now
sudo ./mocmail restore <backup file>   # Restore a backup
```

These backups stay on the server. A backup on the same server protects you from mistakes.

It does very little for you when the hosting company accidentally deletes the server, the disk fails or you forget to update an expired credit card.

**Keep an off-site backup.** The simplest one is a computer at home that pulls the backups every night:

```bash
rsync -av --rsync-path="sudo rsync" you@mail.yourfamily.com:/opt/mocmail/backups/ ~/mocmail-backups/
```

Any machine you own works, or any storage that `rsync` or `rclone` can reach. The [host guide](docs/host-guide.md#copy-backups-to-another-machine) has the details and explains how to [restore onto a fresh server](docs/host-guide.md).

## Bring your old mail

Importing from other providers is not built in yet. Until it is, [imapsync](https://imapsync.lamiral.info) copies a whole mailbox over IMAP from any computer. For Gmail, turn on 2-Step Verification, make an [app password](https://myaccount.google.com/apppasswords), and put each password in its own file so it does not appear in your shell history:

```bash
imapsync --gmail1 --user1 you@gmail.com --passfile1 ~/gmail-pass \
         --host2 mail.yourfamily.com --ssl2 \
         --user2 you@yourfamily.com --passfile2 ~/new-pass
```

You can run it again later; it copies only what is new. Copying years of mail takes hours. We have not tested every provider, so check a few folders before you tell Google goodbye. Calendars and contacts move separately: export them from Google and import them in your calendar and contacts apps.

## Routine maintenance

```bash
sudo ./mocmail status                # Report on the state of the collective
sudo ./mocmail update                # Back up, then install the newest release
sudo ./mocmail reset-host-password   # For the host who forgot the setup page's password
```

Most other administration happens in the browser.

Adding an address, making a new invitation link for a forgotten password, changing a sending limit or disabling an account requires no command-line work.

## Questions from the floor

### Is this actually free?

The software is free. The server costs money. Domain registration costs money. Higher sending volumes cost money.

We have no premium edition, enterprise sales department or plans to introduce a revolutionary new pricing model.

### Who can read my mail?

You can.

Your server administrator can, too. They control the machine and can reset your password. Choose an administrator you trust. Ideally one who comes to dinner.

The outbound sending service, SMTP2GO, processes messages sent to external addresses and keeps its own records of them. Your choice of mail application may introduce additional third parties.

You control your domain, your mailbox and where your mail is stored. This is not an end-to-end encrypted email system.

### Will my mail land in spam?

Sometimes. So will Google's.

Outgoing messages are authenticated for your domain and delivered through an established sending service. The setup page checks that the necessary DNS records are in place.

No mail provider can guarantee inbox placement.

### What happens if the sending service shuts down?

Your existing mail stays on your server. You can continue receiving mail and exchanging messages with other members of your collective.

External sending will require a replacement service.

The sending integration is deliberately kept separate from the rest of the application to make that possible.

### What happens if this project disappears?

You still have a functioning Stalwart installation, your domain, your data and a copy of the source code.

There is no central service to switch off.

### Can I just install Stalwart myself?

Absolutely. You should, if you enjoy that sort of thing.

This project is for the person who wants to give their parents an email address without learning to run a mail server.

### Can I use this for my business?

You can decide that for yourself.

You are responsible for availability, backups, security, regulatory obligations and the consequences of ignoring any of those things.

There is no service-level agreement.

### Why is this called Means of Correspondence?

The means of production were outside the scope of the first release.

## The Five-Year Plan

- [ ] Make installing a mail server boring.
- [ ] Automated off-site backups.
- [ ] Import mail from existing providers.
- [ ] Additional outbound sending services.
- [ ] Automatic DNS configuration.
- [ ] Shared family mailboxes.
- [ ] Achieve complete independence from Big Mail.

The Central Committee reserves the right to accomplish these objectives ahead of schedule.

## The Mailifesto

Full documentation is available in [`docs/`](docs/).

- [Host guide](docs/host-guide.md): backups, restoring onto a fresh server, updates, `mocmail status` and the most likely problems
- [Design](docs/design.md): what the project does and why
- Defecting from Big Mail (coming later)

## Join the struggle

Issues, pull requests, translations and improvements to the documentation are welcome.

We are particularly interested in hearing from people who tried to install this, got confused and gave up.

Open an issue or a pull request to get started.

## Acknowledgments

Almost everything difficult about this project was solved by people who gave their work away.

- [Stalwart](https://stalw.art) handles the mail.
- [Roundcube](https://roundcube.net) lets you read it.
- [Docker](https://www.docker.com) puts everything in little boxes.
- [Let's Encrypt](https://letsencrypt.org) provides certificates without charging rent.

## License

Means of Correspondence is released under the MIT License.

Stalwart and Roundcube run as separate, unmodified services under their respective open-source licenses.

You are free to use, modify, redistribute and fork this project.

You may even sell it, although we will have questions about your ideological development.

---

<p align="center">
  <b>Workers of the world, reply all.</b>
</p>
