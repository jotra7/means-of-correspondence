# Host guide

For the person who runs the server. Every command below runs on the server, from the checkout, and needs `sudo`:

```
cd /opt/means-of-correspondence
```

The setup page is at `https://<mail hostname>/setup`, for example `https://mail.example.com/setup`. Webmail is at its own hostname, `https://webmail.example.com/` unless you chose another name at install.

## Behind an existing web server

Use this when the server already runs a web server on ports 80 and 443, for example Caddy for other sites. Install with `--behind-proxy`:

```
sudo ./mocmail install --behind-proxy mail.example.com
```

The mail server still uses ports 25, 465 and 993 itself. The web pages listen only on `127.0.0.1:8480`, plain HTTP. Your web server answers HTTPS for the mail hostname and the webmail hostname and passes both to that port. The install does not change your web server's settings. It prints the site blocks to add and waits up to 30 minutes for them. For Caddy they look like this, with the secret the install prints. Add them to its Caddyfile and reload it with `sudo systemctl reload caddy`:

```
mail.example.com {
	reverse_proxy 127.0.0.1:8480 {
		header_up X-Moc-Proxy-Secret <secret from the install>
	}
}

webmail.example.com {
	reverse_proxy 127.0.0.1:8480 {
		header_up X-Moc-Proxy-Secret <secret from the install>
	}
}
```

Other users and containers on the server can reach `127.0.0.1:8480` too. The secret tells your web server's requests apart from theirs: a request without it is refused. The secret is `MOC_PROXY_SECRET` in `/opt/mocmail/secrets.env`. Keep it only in files that only root and the web server can read. Caddy's Caddyfile is often readable by everyone; change that with `sudo chown root:caddy /etc/caddy/Caddyfile` and `sudo chmod 640 /etc/caddy/Caddyfile`. After a restore, `mocmail restore` prints the blocks again with the secret from the backup; put those in place of the old ones.

Your web server must keep doing these things:

- Pass the `Host` header on as it came. Caddy does this by default.
- Set `X-Forwarded-For` to the visitor's address and replace any value the visitor sent. Caddy does this by default. The sign-in limits count wrong passwords per visitor from this header. Do not add `trusted_proxies` for these sites unless another proxy really sits in front of your web server.
- Pass plain HTTP requests for `/.well-known/acme-challenge/` on the mail hostname on too. The mail server gets its own certificate for ports 465 and 993 this way. Caddy's redirect to HTTPS is fine.

If the install stopped waiting before you added the blocks, add them and run `sudo ./mocmail certificate`. `mocmail status` also checks that the local port refuses requests without the secret, and that the public HTTPS address of both hostnames answers. Backups, restore and update keep this mode.

## Websites

Each person can turn on one personal website at `name.yourfamily.com`, from their own account page. Sites are static: HTML, CSS and images, with no scripts. Websites are off for a person until they turn theirs on. An optional builder writes the site from a conversation.

### Set up

1. Add one DNS record for each domain: an A record named `*` (written `*.yourfamily.com`) that points at the server. The domain's page on the setup page lists it and shows whether it is found.
2. Open Websites on the setup page. It lists every site with its state and this month's builder spending.
3. To show one person's site at the bare domain (`yourfamily.com`), open the domain's page. It offers this once `yourfamily.com` itself points at this server. Choose the person under Website on the domain.

The first time someone visits a site name, the server asks Let's Encrypt for a certificate for it. It does this only for a name a person has turned on, so nobody can use up your certificate limits by guessing names.

### The builder

The builder is off until you save an OpenRouter key on the Websites page, with a model. The key is shown to nobody afterward. Every request the builder makes is paid from that key, so give the key its own spending limit in OpenRouter. Each person can spend $2.00 a month on the builder by default. Change the default on the Websites page, or one person's limit on their page under People. The month is the calendar month in UTC. When OpenRouter answers a request without saying what it cost, the person is charged the rest of their monthly limit. When a request may have been billed but failed, the person is charged an estimate from OpenRouter's prices for the model, or the rest of the limit when no prices are available. So the limit still holds. Turn the builder off with the button on the same page. That removes the key and leaves every site as it is.

### Limits and control

- Each person has 50 MB for their draft, photos and saved versions together. Change it for one person on their page under People.
- Uploads are limited to 60 MB at the web server.
- Stop websites on a person's page stops them from turning one on, and takes theirs offline if it is on. Their files stay. Take offline and Put online do the same for one site. Take offline also gives the draft a new preview link, so an old preview link stops working.
- A site name that is turned on but not published yet, or that is offline, shows an "Under construction" page. A bare domain shows a site only while that site is published and online, and shows nothing otherwise. A site you stopped shows nothing.
- Websites are in the backup. A restore brings them back.

### Site names are public

Every site name appears in the public lists of web certificates, where anyone can find it. The person chooses the name and the domain before turning the site on, and the page tells them so. Do not turn on a website for someone who should not have their name there.

### Behind another web server

Websites work behind another web server only when it is Caddy. Other web servers cannot get a certificate for a new name on request. `mocmail install --behind-proxy` and `mocmail certificate` print the extra blocks for Caddy: one for the global options at the top of the Caddyfile, and a catch-all `https://` block. The catch-all must come after all your other sites. It uses `tls { on_demand }` and passes to `127.0.0.1:8480` with the same secret as the other blocks. The global block asks `http://127.0.0.1:8480/moc-site-check` before Caddy requests a certificate. The printed blocks have no port 80 redirect for site names, so `http://name.yourfamily.com` does not redirect to HTTPS unless you add a redirect yourself. If you run a different web server, the mail server and webmail work as before and websites stay unavailable.

## What the server keeps

All mail, calendars, contacts, addresses, passwords and settings live in Docker volumes on the server. People's websites are in one of them. The server's own secrets live in `/opt/mocmail/secrets.env`. A backup holds all of these in one file.

A backup file contains those secrets. Treat it like a password: keep it private and never post it.

## Keep the checkout owned by root

`mocmail` runs as root and uses the files in the folder you cloned. Anyone who can write to that folder, or to a folder above it, could take over the server. Keep the checkout owned by root and writable only by root, for example under `/opt`:

```
sudo git clone <repository address> /opt/means-of-correspondence
```

`mocmail install`, `update`, `restore`, `backup-timer` and `reset-host-password` stop with a message if the checkout or a folder above it is not owned by root, or if other users can write to it.

The nightly timer does not run from the checkout. `mocmail install`, `update` and `backup-timer` put a copy of the script at `/opt/mocmail/bin/mocmail`, owned by root, and the timer runs that copy. It only makes backups.

Only one `mocmail` command runs at a time. If another one is running (the nightly backup, for example), a new one stops with "Another mocmail command is running. Try again when it finishes."

## Backups

`mocmail` writes a backup every night at 03:30 server time. You can also make one at any time:

```
sudo ./mocmail backup
```

The backup stops the mail server, the web front and webmail for a few seconds. Sending servers retry any mail sent to you during that time. The file goes to `/opt/mocmail/backups/mocmail-<date and time>.tar.gz`, readable only by root. The newest 7 stay and older ones are removed.

Check the nightly timer with `systemctl list-timers mocmail-backup.timer`.

### Copy backups to another machine

Backups on the same server do not help if the server is lost. Copy them to a second machine you own. This example pulls them to a computer at home, and you can run it from cron there:

```
rsync -av --rsync-path="sudo rsync" you@mail.example.com:/opt/mocmail/backups/ ~/mocmail-backups/
```

The `sudo` is needed because the folder is private to root. If your login cannot use `sudo rsync` without a password, copy the files with a root login instead. Keep the copies private too.

## Restore onto a fresh server

Use the same mail hostname as the old server. `mocmail restore` reads the whole backup file first and stops if it is damaged or cut short. It also stops if the backup's data will not fit on the disk, before it deletes anything.

1. Rent the new server and install Docker, as in the install steps.
2. Point the mail hostname's and the webmail hostname's DNS records at the new server's address. Wait until they resolve.
3. Copy the backup file to the new server and run the install with the same hostname (and the same `--webmail` name, if you chose one):
   ```
   sudo ./mocmail install mail.example.com
   ```
   Do not open the setup page it mentions.
4. Restore:
   ```
   sudo ./mocmail restore /path/to/mocmail-20261221-033000Z.tar.gz
   ```
   A backup made before websites existed restores without them and says so. A fresh install has no people, so the restore asks nothing. It prints how many people and domains the mail server holds. Mail, calendars, contacts, extra addresses, passwords and your host password come back as they were.
5. Run `sudo ./mocmail status` and check that the certificates become valid. They are requested again for the new server and can take a few minutes.

`mocmail restore` refuses to replace a server that already has people on it, unless you type its hostname at the question. Before it replaces anything there, it makes a backup of that server. It also refuses a backup made for a different hostname.

## Update

```
sudo ./mocmail update
```

It makes a fresh backup first, then fetches the newest release, rebuilds, restarts and re-applies the mail server settings. It prints the old and new version. If it stops partway, it says where your backup is. Mail stops for a short time while services restart.

## Forgotten host password

```
sudo ./mocmail reset-host-password
```

It removes the setup page's password, signs out every browser that is signed in to the setup page, and prints a new one-time setup code. Open the setup page, enter the code and choose a new password. People's own passwords do not change.

## Read `mocmail status`

```
sudo ./mocmail status
```

- DNS: where the mail hostname and the webmail hostname point. Each should be this server's address. A warning about an IPv6 (AAAA) record is explained below.
- Services: each one should say `running`. `roundcube` and `front` may take a minute after a start.
- Certificates: port 993 on the mail hostname is for mail apps. Port 443 is for web pages, on the mail hostname and the webmail hostname. Each should say `valid until` a future date. `NOT VALID` or `no certificate` means the server could not get one yet. Check that ports 80 and 443 are open from the internet and that the hostname points at this server.
- Disk: the size of the websites and of the backup folder.
- Settings: the names of the settings in the secrets file. Values are never shown.

## No IPv6 records

Give the mail hostname and the webmail hostname A records only. Over IPv6, Docker passes every connection on from one inside address, so the server cannot tell IPv6 visitors apart. One person's wrong passwords would then block sign-in for everyone who comes over IPv6. The install, `mocmail status` and each domain's page on the setup page warn when either hostname has an AAAA record.

## The three most likely problems

### Port 25 is blocked by the provider

Symptom: nobody outside can send mail to your addresses. Many rented servers block outgoing port 25, which does not matter here, because outgoing mail leaves through SMTP2GO. Incoming port 25 must be open.

Check: from another machine, run `nc -vz mail.example.com 25`. If it does not connect, check the provider's firewall page and the server's own firewall (`sudo ufw status`). Some providers block port 25 on new accounts until you ask them to open it.

### A DNS record is missing

Symptom: mail to you bounces, mail from you goes to spam, or SMTP2GO will not verify the domain.

Check: on the setup page, open Domains, then the domain. It lists each record with Found or Missing. Compare each one with what your DNS provider shows. The usual misses are the `MX` record and the records SMTP2GO gives for the domain. A new record can take up to a few hours to be seen everywhere.

### The SMTP2GO limit is reached

Symptom: mail to other providers is delayed or refused. The free plan allows 200 emails a day and 1,000 a month. Over the daily limit, mail waits in SMTP2GO's queue. Over the monthly limit, it is refused.

Check: the Sending section of the setup page shows today's sending. If the family needs more, change the plan in your SMTP2GO account. A single person's runaway sending is held back by the daily limit you set for that person.

## Things that surprise people

- An invite link that was used already: if a person opened their invite link and their new password was refused, the link is spent. Make a new link for them on the setup page, under People.
- Sending limits reset: saving people's sending limits can reset their counts for the day. A person who was near the limit can send again.
- Vacation replies work, forwarding does not: people can set an out-of-office reply. They cannot set automatic forwarding to another address, because the mail server runs no redirects.
- Webmail has its own address: `/webmail` on the mail hostname sends people on to the webmail hostname, so old bookmarks keep working.
- Webmail uses the Means of Correspondence skin by default. To change it, open **Settings → Preferences → User Interface**, choose **Elastic** or **Means of Correspondence** under **Interface skin**, then save. The choice applies only to your account.
- Sign in once per browser at either webmail or **My account**. Use **Open webmail** on your account page or **My account** in the webmail header to switch. If your browser pauses on the sign-in page, choose **Continue**.
- The two member sessions last up to an hour. Signing out of either ends both in that browser. An open tab can still display content it already loaded until it makes another request. Host setup has a separate sign-in and sign-out.
- After the single sign-on update, sign in once more. When changing a password or using a replacement invitation, sign in again on other devices. Save any open drafts before updating.
