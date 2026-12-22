# Design: personal websites, with an optional AI builder

Status: Approved by John 2026-12-21; updated to match the build.

## Why

Means of Correspondence gives a family email on its own domain. A website for each person on that same domain makes the server more useful to the host, and a builder that makes the site from a conversation is a feature people show each other. The goal is to draw in more hosts.

## What it is

- Every person can turn on a website at `name.ourfamily.com`. Websites are off until the person turns theirs on. The host can also show one person's site at the bare `ourfamily.com`.
- Hosting is built in and free. A person can upload their own files or start from a starter page in the poster style, with their name on it.
- The AI builder is an add-on. The host pastes an OpenRouter key to turn it on. A person then describes the site on their own page (`/me`), and the builder writes it.
- Sites are static: HTML, CSS, images and fonts. Published pages run no JavaScript.
- Nothing goes live until the person presses Publish. A preview is available first. Earlier versions are kept, and the person can put one back.

### What the host does

1. Adds one DNS record per domain: `*.ourfamily.com` pointing at the server. The domain page lists it with the other records and shows it as found or missing.
2. Optionally adds the bare domain: the domain page offers it only when `ourfamily.com` already points at the server, and the host chooses which person's site appears there. (Claude's call: a family page owned by the host would need a second set of builder pages for the host, who has no `/me` page. A host who wants a family page can give it to a person, for example `family@ourfamily.com`.)
3. Optionally turns on the builder on a new setup page, Websites:
   - pastes an OpenRouter key and chooses a model,
   - sets a monthly spending cap per person in US dollars (default $2), and can change it for one person,
   - sees this month's spending per person, and the key's own OpenRouter limit and remaining balance when the key has one.
4. Can stop one person from turning on a website, before or after they have one, and can take any site offline with one button. Stopping a person takes their site offline. Both keep the files.
5. Can change one person's storage limit (default 50 MB).

```
Websites
  Builder        on   model: (chosen model)   [Change]
  OpenRouter key limit: $20.00 a month, $14.10 left
  Default cap    $2.00 a month per person      [Change]

  mom     mom.ourfamily.com     live   $0.41 this month   [Take offline]
  dave    dave.smithclan.org    draft  $1.97 of $2.00     [Take offline]
```

### What a person does

On `/me`, a new Website section. Before the person turns their website on, it shows one button, Turn on my website, and a field for the site name, filled in with the part of their address before the @. The page says: "This name will be public. Anyone can find it in the public lists of web certificates." The person can change the name, and choose any domain they have an address on, before turning the site on. (Claude's call: every certificate is published in public logs, so a site name that matches an address tells spammers the address exists. Nobody gets a site name, and no certificate is requested, until they choose to.)

Once it is on:

```
Your website: mom.ourfamily.com          live, published 3 Dec

  [Build with the assistant]   [Upload files]   [Versions]

  Assistant: $0.41 of $2.00 used this month
```

- Build with the assistant: a conversation page. The person types what they want ("a page about my garden, with the three photos I uploaded, in green"). The builder changes the draft and replies in a sentence or two. A Preview link opens the draft as visitors would see it. Publish makes the draft live.
- Upload files: photos for the builder to use, or a whole site as a zip file, which replaces the draft.
- Versions: a list of published versions with dates. Put back publishes an earlier one.

When the person reaches their cap, the conversation page says so and shows the date the cap resets. Upload and publish still work.

## Goals

- A person with no web experience gets a good-looking one-page site in under ten minutes of conversation.
- A family of five building and editing sites spends under $5 a month on the builder with the default model.
- No new service to run, no new Python dependency, and the server still fits in 1 to 2 GB of memory.
- Sites are in the backup and come back with a restore, without making the nightly copy much bigger.

## Not in the first version

- JavaScript on published sites, forms, comments, contact pages, visitor counts.
- Server-side code of any kind (PHP, Python, a database behind a site).
- Custom domains for a site other than the host's own mail domains.
- Several sites per person, or blogs with dated posts generated from a list.
- A builder paid for any way other than the host's OpenRouter key.
- Letting the builder fetch web pages or images from outside the server.

## What would make it a failure

- A published page runs code in a visitor's browser, or collects anything a visitor types. Phishing pages and miners on the host's domain would harm the host's mail reputation and the people who visit.
- A person, or the builder working for them, can read or change another person's site, the host's setup, or anyone's mail.
- The builder spends more than the cap the host set, beyond one bounded overshoot (see Spending).
- A photo published with the GPS location of the family's home in it.
- A site going live that the person did not press Publish for.
- Setting up websites breaks mail, or a site certificate problem stops the mail hostname from getting its certificate.

## Constraints

- OpenRouter returns the cost of each request in the response's usage data. `GET https://openrouter.ai/api/v1/key` returns the key's `limit`, `limit_remaining`, `limit_reset` and `usage`. A key with no limit returns a null limit.
- The front pages use no JavaScript today. The new pages keep that.
- Caddy gets certificates by TLS-ALPN on port 443 in the default mode. In behind-proxy mode the host's own web server ends TLS.
- The front's cookies have no Domain attribute, so a browser never sends them to `name.ourfamily.com`. Sites on the same parent domain still count as the same site for the browser's SameSite rule, so every front form must keep its CSRF token check.

## Approaches considered (the builder)

1. Our own small agent inside the front. Chosen by John on 2026-12-21. The model gets a short list of tools that we write: list, read, write and delete files in that one person's draft, and list their uploaded photos. It has no shell and no network. It is plain Python calling OpenRouter with httpx, which the front already uses.
2. An existing coding agent (aider, opencode) in a container for each edit. More capable at once, but built around a shell, so it is much harder to keep inside one person's folder, and it adds a large image to a small server.
3. Templates only, with the model filling in text. Safest and cheapest, but every site looks the same, which works against drawing in hosts.

John also chose on 2026-12-21: static sites only, and no JavaScript on published sites.

## How it works

### Where files live

A new Docker volume, `sites`, is mounted read and write in the front and read-only in Caddy:

```
people/<person-id>/draft/            the files being edited
people/<person-id>/uploads/          photos the person uploaded
people/<person-id>/versions/<n>/     each published version
hosts/<name>.<domain>                link to people/<person-id>/versions/<n>, or to placeholder
hosts/<domain>                       link to a version, for a bare domain
previews/<token>                     link to people/<person-id>/draft
placeholder                          the shared "Under construction" page
```

Caddy reads only `hosts/` and `previews/`, so the web server needs no list of sites. A site name links to its live version while the site is published, online and allowed. A site that is allowed but not published yet, or published but offline, links to `placeholder`: a page in the poster style that says "Under construction" and shows no site name, because one folder serves every site. A site the host stopped has no link, so it has no page. A bare domain links only to a published, online site. The front writes `placeholder` fresh from its templates on every start, so an update changes it. The front writes each link next to the old one and renames it into place, so a visitor never meets a missing site halfway through a change. When the front starts, it makes the links again from its database (`rebuild_links()`), so a restore needs nothing else.

The person ID is Stalwart's account ID, never a name typed by anyone, so no path is built from user input. File names inside a site are checked against a fixed pattern: lower-case letters, digits, `-`, `_`, `.` and `/`, no `..`, no leading dot, at most 4 folder levels.

Publish hard-links every draft file into a new version folder, then moves the host link to it in one atomic rename. Nothing changes a draft file in place: the builder, the zip import and the starter page write a new file and rename it over the old one. So a published version never changes, and a file that did not change since the last version uses no extra space. The last 20 versions are kept. Each person has 50 MB for draft, uploads and all versions together, and a file hard-linked into several places counts once. A version that a publish removes does not count when that publish checks the limit. The person can delete photos on their page to free space, and the host can change the limit for one person.

### Which name a site gets

The person chooses the site name when they turn the website on (see What a person does). It is a single label: lower-case letters, digits and `-`, 1 to 40 characters. The person also chooses the domain, from the domains they have an address on; the first address's domain is chosen to begin with. One person has one site name. The names `mail`, `webmail`, `www`, `autoconfig`, `autodiscover`, `mta-sts`, `_dmarc`, and the labels the install's own hostnames use, are reserved, and a name already taken on that domain is refused. The person can change the name later; the old name stops answering. (Claude's call.)

### Serving and certificates

Caddy serves `*.ourfamily.com` (and the bare domain when the host turned it on) from `hosts/<the Host header>`, with on-demand TLS. Only a single safe name matches, so a Host header cannot reach outside `hosts/`. Uploads to the front stop at 60 MB, enforced by Caddy. Before it asks for a certificate, Caddy calls a front endpoint that answers yes only for a site name a person has turned on, or a bare domain the host turned on. So no certificate is requested for a random name, and the Let's Encrypt limits are not spent on scanners. (Claude's call: a wildcard certificate would need DNS API access, which the project does not take.)

Every site response carries:

```
Content-Security-Policy: default-src 'none'; img-src 'self' data:;
  style-src 'self' 'unsafe-inline'; font-src 'self'; form-action 'none';
  frame-ancestors 'none'; base-uri 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
```

Only these file types are served: .html, .css, .png, .jpg, .jpeg, .gif, .webp, .svg, .ico, .woff2, .txt. Anything else answers 404. A folder address without the last slash, such as `/about`, redirects to `/about/` when the folder has an `index.html`.

Behind-proxy mode: websites work only when the host's web server is Caddy, because other web servers cannot get a certificate for a new name on request without DNS API access. `mocmail install` and `mocmail certificate` print the extra blocks for the host's Caddy: a global `on_demand_tls` block that asks `http://127.0.0.1:8480/moc-site-check`, and a catch-all `https://` block with `tls { on_demand }` that passes to `127.0.0.1:8480` with the same proxy secret. The check path answers without the secret, because it reveals only names already in public certificate logs. The Websites page tells a host whose block is missing that websites are not available on this server. (Claude's call.)

### Preview

The draft is served at `name.ourfamily.com/.draft/<token>/` with the same headers as the live site. The token is random, changes on every publish and when the host takes the site offline, and is shown only on the person's own pages. Anyone with the link can see the draft; the conversation page says so. (Claude's call: a preview on the mail hostname would put a page anyone can write into on the same origin as the sign-in pages.)

### The builder

- The conversation page posts the person's message as an ordinary form. The front runs the builder in a background thread and the page reloads itself every 3 seconds (a meta refresh) until the reply is ready. One builder run per person at a time.
- Each run sends the model: a fixed system prompt, the person's display name, the list of files in the draft and in uploads, the last 20 messages of the conversation, and the new message. The model can call these tools, each one working only in that person's folders:
  - `list_files()`
  - `read_file(path)`
  - `write_file(path, content)`, text files only, at most 200 KB each
  - `delete_file(path)`
  - `list_uploads()`, names, sizes and image dimensions
  - `copy_upload(name, path)`, puts one of the person's photos into the draft as a hard link to the upload, because the model cannot write binary files itself. Uploads are never changed after they are saved, so the photo counts once.
- A run stops after 25 tool calls or when the model answers without a tool call.
- `write_file` refuses a file with a `<script` tag, an `on...=` event attribute or a `javascript:` URL, and tells the model why. The Caddy header is what protects visitors; the refusal keeps the preview honest about what will work.
- Uploaded files and the person's messages are the only outside text the model reads. It has no network, so text in a file cannot send anything anywhere.
- The conversation is stored in the front's SQLite database per person. The person can clear it.

### Spending

- Each OpenRouter response's cost is added to the person's total for the month, in SQLite, together with the model and the token counts.
- A request that may have been billed but gave no usable answer (a read timeout, a dropped connection, a body that does not parse) is charged an estimate from the model's prices. A valid answer with no cost is charged as the rest of the cap. A request that was never sent is charged nothing. So the cap holds when OpenRouter says nothing.
- Before every request (not every run), the front checks the person's month total against their cap. The month is the calendar month in UTC. A run that reaches the cap stops, keeps what it wrote, and tells the person. The bounded overshoot is the cost of one request, held down by a `max_tokens` limit on every request.
- Before every request the front also checks that no more than 3 builder runs are active on the whole server.
- The Websites page reads `GET /api/v1/key` when it opens, and shows the key's limit and remaining balance. When OpenRouter refuses a request for credit, the person sees "The assistant is out of credit. Ask (host's name)." and the host's page shows the same.
- The OpenRouter key is stored with the other secrets the front keeps, is never shown again after it is pasted, and never reaches a browser.

### Uploads

- Photos: .jpg, .png, .gif and .webp, at most 10 MB each, checked by their first bytes as well as their names. Location and other metadata are removed from JPEG (APP1 segments), PNG (eXIf and text chunks) and WebP (EXIF and XMP chunks) before the file is stored. HEIC is refused with a message saying to choose "Most Compatible" or to export as JPEG.
- A zip file replaces the draft. Each entry is checked like a written file; entries with other paths or types are skipped and listed. At most 50 MB unpacked, at most 500 files.
- Each person has a storage limit for draft, uploads and all versions together, default 50 MB, which the host can change. Hard-linked files count once. The front's upload form is capped at 60 MB by Caddy. (Claude's call: the nightly backup stops mail while it copies everything, so a family of five should add at most about 250 MB.)

### Backups

`mocmail backup` and `restore` include the `sites` volume in the same nightly copy. One tar archive keeps hard links between its files, so versions stay small. The conversation and spending records are in the front's database, which is already backed up. A backup made before websites existed still restores, and `mocmail restore` says "This backup has no websites." `mocmail status` shows the size of the websites beside the size of the backup folder.

## Left to the builder

- The system prompt and the default model. The model should be cheap, good at HTML and CSS, and support tool calls on OpenRouter.
- The exact page layouts, following the existing front templates.
- How the conversation page shows tool activity, if at all, while the builder works.

## Tests

Codex writes them, from these statements of what a person must not get wrong:

- A published page cannot run a script or send a form, even when a person uploads a zip containing them.
- One person cannot read or change another person's draft, uploads, versions or conversation, through the pages or through the builder's tools.
- A file path from the model or a zip cannot reach outside that person's folder.
- The builder stops at the cap.
- A photo's location is gone after upload.
- No certificate is requested for a name nobody turned on.
- Nothing goes live without Publish, and Put back restores exactly the earlier files.
- A restore brings the sites back.
