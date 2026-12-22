# How personal websites work

Every person with an address can have a website on the same domain, for example `mom.ourfamily.com`. Hosting is built in and free. An optional AI builder writes the site from a conversation, paid for with the host's OpenRouter key.

## What it is

- A person can turn on a website at `name.ourfamily.com`. Websites are off until the person turns theirs on.
- The host can also show one person's site at the bare domain, `ourfamily.com`.
- A person can upload their own files, or start from a starter page in the poster style with their name on it.
- The AI builder is an add-on. The host pastes an OpenRouter key to turn it on. A person then describes the site on their account page (`/me`), and the builder writes it.
- Sites are static: HTML, CSS, images and fonts. Published pages run no JavaScript.
- Nothing goes live until the person presses Publish. A preview is available first. Earlier versions are kept, and the person can put one back.

## What the host does

1. Adds one DNS record per domain: `*.ourfamily.com` pointing at the server. The domain page lists it with the other records and shows it as found or missing.
2. Optionally adds the bare domain. The domain page offers this only when `ourfamily.com` already points at the server. The host chooses which person's site appears there. The host has no `/me` page, so a family page belongs to a person, for example `family@ourfamily.com`.
3. Optionally turns on the builder on the Websites setup page:
   - pastes an OpenRouter key and chooses a model,
   - sets a monthly spending cap per person in US dollars (default $2), and can change it for one person,
   - sees this month's spending per person, and the key's own OpenRouter limit and remaining balance when the key has one.
4. Can stop one person from turning on a website, before or after they have one, and can take any site offline with one button. Only the host can put a site they took offline back online. Stopping a person takes their site offline. Both keep the files.
5. Can change one person's storage limit (default 50 MB).

```
Websites
  Builder        on   model: (chosen model)   [Change]
  OpenRouter key limit: $20.00 a month, $14.10 left
  Default cap    $2.00 a month per person      [Change]

  mom     mom.ourfamily.com     live   $0.41 this month   [Take offline]
  dave    dave.smithclan.org    draft  $1.97 of $2.00     [Take offline]
```

## What a person does

On `/me`, the Website section first shows one button, Turn on my website, and a field for the site name. The field starts with the part of their address before the @. The page says: "This name will be public. Anyone can find it in the public lists of web certificates." The person can change the name, and choose any domain they have an address on, before turning the site on.

Site names are chosen by the person because every certificate is published in public logs. A site name that matches an address would tell spammers that the address exists. Nobody gets a site name, and no certificate is requested, until they choose one.

Once the site is on:

```
Your website: mom.ourfamily.com          live, published 3 Dec

  [Build with the assistant]   [Upload files]   [Versions]

  Assistant: $0.41 of $2.00 used this month
```

- Build with the assistant opens a conversation page. The person types what they want, for example "a page about my garden, with the three photos I uploaded, in green". The builder changes the draft and replies in a sentence or two. A Preview link opens the draft as visitors would see it. Publish makes the draft live.
- Upload files takes photos for the builder to use, or a whole site as a zip file, which replaces the draft.
- Versions lists published versions with dates. Put back publishes an earlier one again.

The person can also take their own site offline and bring it back, and rename it.

When the person reaches their cap, the conversation page says so and shows the date the cap resets. Upload and Publish still work.

## Where files live

A Docker volume, `sites`, is mounted read and write in the front and read-only in Caddy:

```
people/<person-id>/draft/            the files being edited
people/<person-id>/uploads/          photos the person uploaded
people/<person-id>/versions/<n>/     each published version
hosts/<name>.<domain>                link to people/<person-id>/versions/<n>, or to placeholder
hosts/<domain>                       link to a version, for a bare domain
previews/<name>.<domain>/<token>     link to people/<person-id>/draft
placeholder                          the shared "Under construction" page
```

Caddy reads only `hosts/` and `previews/`, so the web server needs no list of sites.

- While a site is published, online and allowed, its name links to its live version.
- A site that is allowed but not published yet, or published but offline, links to `placeholder`. This page in the poster style says "Under construction". It shows no site name, because one folder serves every site.
- A site the host stopped has no link, so it has no page.
- A bare domain links only to a published, online site.

The front writes `placeholder` fresh from its templates on every start, so an update changes it. The front writes each new link next to the old one and renames it into place, so a visitor never sees a missing site during a change. On every start the front also rebuilds all links from its database, so a restore needs nothing else.

The person ID is Stalwart's account ID, never a name that anyone typed, so no path is built from user input. File names inside a site must match a fixed pattern: lower-case letters, digits, `-`, `_`, `.` and `/`, no `..`, no part that starts with a dot, and at most 4 folder levels.

## Versions and storage

Publish hard-links every draft file into a new version folder, then moves the site's link to it in one atomic rename. Nothing changes a draft file in place: the builder, the zip import and the starter page write a new file and rename it over the old one. So a published version never changes, and a file that did not change since the last version uses no extra space.

Put back copies an earlier version into a new version on top, in the same way.

The last 20 versions are kept. Each person has 50 MB for draft, uploads and all versions together. A file hard-linked into several places counts once. A version that a publish removes does not count when that publish checks the limit. The person can delete photos on their page to free space, and the host can change the limit for one person.

The nightly backup stops mail while it copies everything, so the default limit keeps a family of five to about 250 MB of extra data.

## Site names

A site name is a single label: lower-case letters, digits and `-`, 1 to 40 characters, not starting or ending with `-`. The person chooses the domain from the domains they have an address on. Their first address's domain is selected to begin with. One person has one site name.

These names are reserved: `mail`, `webmail`, `www`, `autoconfig`, `autodiscover`, `mta-sts`, `_dmarc`, and the first labels of the install's own mail and webmail hostnames. A name already taken on that domain is refused.

The person can change the name later. The old name stops answering, and the preview link changes. If the host removes the person's last address on the site's domain, the site goes offline, its name stops answering and gets no certificate, and its preview link stops. This lasts until the person moves the site to a domain they still have, or the address comes back and the site is put online.

## Serving and certificates

Caddy serves `*.ourfamily.com`, and the bare domain when the host turned it on, from `hosts/<the Host header>`, with on-demand TLS. Only a single safe name matches, so a Host header cannot reach outside `hosts/`.

Before Caddy asks for a certificate, it calls a front endpoint. The endpoint answers yes only for a site name a person has turned on, or a bare domain the host turned on. So no certificate is requested for a random name, and scanners cannot use up the Let's Encrypt limits. A wildcard certificate would need DNS API access, which the project does not take.

Every site response carries these headers:

```
Content-Security-Policy: default-src 'none'; img-src 'self' data:;
  style-src 'self' 'unsafe-inline'; font-src 'self'; form-action 'none';
  frame-ancestors 'none'; base-uri 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
```

The policy stops any script from running and any form from sending, even in files a person uploaded. A phishing page or a miner on the host's domain would harm the host's mail reputation and the people who visit.

Only these file types are served: .html, .css, .png, .jpg, .jpeg, .gif, .webp, .svg, .ico, .woff2 and .txt. Anything else answers 404. A folder address without the last slash, such as `/about`, redirects to `/about/` on the same site when the folder has an `index.html`.

The front's cookies have no Domain attribute, so a browser never sends them to `name.ourfamily.com`. Sites on the same parent domain still count as the same site for the browser's SameSite rule, so every front form checks a CSRF token.

### Behind another web server

Websites work behind another web server only when that server is Caddy. Other web servers cannot get a certificate for a new name on request without DNS API access. `mocmail install` and `mocmail certificate` print the extra blocks for the host's Caddy:

- a global `on_demand_tls` block that asks `http://127.0.0.1:8480/moc-site-check`,
- a catch-all `https://` block with `tls { on_demand }` that passes to `127.0.0.1:8480` with the same proxy secret.

The check path answers without the secret, because it reveals only names already in public certificate logs. The Websites page tells a host whose block is missing that websites are not available on this server.

## Preview

The draft is served at `name.ourfamily.com/.draft/<token>/` with the same headers as the live site. The token is random. It changes on every publish, when the site is renamed, when the host takes the site offline and when the person loses their last address on the site's domain. It is shown only on the person's own pages. Anyone with the link can see the draft, and the conversation page says so.

The preview is on the site's own name, and works only there: a token opened on another site's name finds nothing. On the mail hostname it would put a page that anyone can write into on the same origin as the sign-in pages.

## The builder

The builder is a small agent inside the front. The model gets a short list of tools that work only in that one person's folders. It has no shell and no network, which keeps it inside one person's folder and adds nothing large to a small server. It is plain Python that calls OpenRouter with httpx.

- The conversation page posts the person's message as an ordinary form. The front runs the builder in a background thread, and the page reloads itself every 3 seconds until the reply is ready. One builder run per person runs at a time.
- Each run sends the model a fixed system prompt, the person's display name, the list of files in the draft and in uploads, the last 20 messages of the conversation, and the new message.
- The default model is `anthropic/claude-haiku-5.5`. The host can choose another on the Websites page.
- The model can call these tools:
  - `list_files()`
  - `read_file(path)`
  - `write_file(path, content)`, text files only, at most 200 KB each
  - `delete_file(path)`
  - `list_uploads()`, which gives names, sizes and image dimensions
  - `copy_upload(name, path)`, which puts one of the person's photos into the draft as a hard link to the upload, because the model cannot write binary files. Uploads never change after they are saved, so the photo counts once.
- A run stops after 25 tool calls, or when the model answers without a tool call.
- `write_file` refuses a file with a `<script` tag, an `on...=` event attribute or a `javascript:` URL, and tells the model why. The site headers protect visitors. The refusal keeps the preview true to what will work.
- Uploaded files and the person's messages are the only outside text the model reads. The model has no network, so text in a file cannot send anything anywhere.
- The front stores the conversation in its SQLite database, per person. The person can clear it.

## Spending

- The front adds the cost of each OpenRouter response to the person's total for the month, in SQLite, with the model and the token counts. OpenRouter returns the cost in each response's usage data.
- A request that may have been billed but gave no usable answer (a read timeout, a dropped connection, a body that does not parse) is charged an estimate from the model's prices. A valid answer with no cost is charged as the rest of the cap. A request that was never sent costs nothing. So the cap holds when OpenRouter reports no cost.
- Before every request, the front checks the person's month total against their cap. The month is the calendar month in UTC. A run that reaches the cap stops, keeps what it wrote, and tells the person. The most it can go over is the cost of one request, held down by a `max_tokens` limit of 8,000 on every request.
- Before every request, the front also checks that no more than 3 builder runs are active on the whole server.
- The Websites page reads OpenRouter's `GET /api/v1/key` when it opens, and shows the key's limit and remaining balance. A key with no limit shows none.
- When OpenRouter refuses a request for lack of credit, the person sees "The assistant is out of credit. Ask (host's name)." The host's page shows the same.
- The OpenRouter key is stored with the other secrets the front keeps. It is never shown again after it is pasted, and it never reaches a browser.

## Uploads

- Photos can be .jpg, .png, .gif or .webp, at most 10 MB each. The front checks the first bytes of each file as well as its name.
- Before a photo is stored, the front removes its location and other metadata: EXIF, XMP and comments from JPEG, eXIf and text chunks from PNG, EXIF and XMP chunks from WebP, and comments and application data from GIF. A published photo does not show where it was taken.
- HEIC photos are refused with a message that says to choose Most Compatible on the iPhone, or to export as JPEG.
- A zip file replaces the draft. Each entry is checked like a written file. Entries with other paths or types are skipped and listed. A zip can hold at most 500 files and 50 MB unpacked.
- Caddy limits any upload to the front to 60 MB.

## Backups

`mocmail backup` and `mocmail restore` include the `sites` volume in the same nightly archive. A tar archive keeps the hard links between its files, so versions stay small. The conversations and spending records are in the front's database, which is in the same backup. A backup made before websites existed still restores, and `mocmail restore` says "This backup has no websites." `mocmail status` shows the size of the websites beside the size of the backup folder.

## What it does not do

- JavaScript on published sites, forms, comments, contact pages or visitor counts.
- Server-side code of any kind, such as PHP, Python or a database behind a site.
- Sites on domains other than the host's own mail domains.
- More than one site per person, or blogs with dated posts made from a list.
- A builder paid for any way other than the host's OpenRouter key.
- Fetching web pages or images from outside the server for the builder.
