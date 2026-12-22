"""Personal websites: folders, names, versions and links.

Layout in the sites volume:

    people/<person-id>/draft/      files being edited
    people/<person-id>/uploads/    photos the person uploaded
    people/<person-id>/versions/<n>/   each published version
    hosts/<name>.<domain>          -> ../people/<person-id>/versions/<n>
                                      or ../placeholder
    hosts/<domain>                 -> a version, for a bare domain
    previews/<name>.<domain>/<token>   -> ../../people/<person-id>/draft
    placeholder                    -> .placeholder-<random>/, the
                                      "Under construction" page

The web server reads only hosts/ and previews/. A preview link sits under the
site's own host name, so it works only on that site's address. A site name links to its live
version while the site is published, online and allowed. A site that is
allowed but not published, or published but offline, links to the shared
placeholder. A site the host stopped, or whose person has no address left
on its domain, has no link and no preview. A bare domain links only to
a published, online, allowed site. Every change to a link writes a new link
next to it and renames it over the old one, so a visitor never meets a
missing site halfway through a change.

All functions take the person ID (Stalwart's account ID). No path is built
from a name typed by a person.
"""

from __future__ import annotations

import contextlib
import dataclasses
import html
import logging
import os
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import time
from pathlib import Path
from typing import Literal

from . import auth
from .config import MOC_HOSTNAME, MOC_WEBMAIL_HOSTNAME

log = logging.getLogger(__name__)

SITES_ROOT = Path(os.environ.get("MOC_SITES", "/sites"))
TEMPLATES = Path(__file__).parent / "site_templates"
POSTER = Path(__file__).parent / "static" / "poster.webp"
PLACEHOLDER_TARGET = "../placeholder"

KEEP_VERSIONS = 20
DEFAULT_STORAGE_MB = 50


def _first_label(hostname: str | None) -> set[str]:
    return {hostname.partition(".")[0].lower()} if hostname else set()


RESERVED: frozenset[str] = frozenset(
    {"mail", "webmail", "www", "autoconfig", "autodiscover", "mta-sts", "_dmarc"}
    | _first_label(MOC_HOSTNAME)
    | _first_label(MOC_WEBMAIL_HOSTNAME)
)
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")
# Lower-case letters, digits, "-", "_", "." and "/". No ".." anywhere, no part
# starting with a dot, at most 4 folder levels (5 parts).
PATH_RE = re.compile(
    r"^(?!.*\.\.)[a-z0-9_-][a-z0-9._-]*(?:/[a-z0-9_-][a-z0-9._-]*){0,4}$"
)
SERVED_TYPES: frozenset[str] = frozenset(
    {".html", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
     ".woff2", ".txt"}
)
_PERSON_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN_RE = re.compile(rf"^(?:{_LABEL}\.)+{_LABEL}$")

# One writer at a time. Sites change rarely and each change is short.
_lock = threading.RLock()


class SiteError(Exception):
    """The message is page text for the person."""


MSG_FORBIDDEN = "Your host has turned websites off for you."


@dataclasses.dataclass
class Site:
    person_id: str
    name: str
    domain: str
    live_version: int | None
    offline: bool
    preview_token: str
    allowed: bool
    # The host took the site offline; only the host can put it online.
    offline_by_host: bool = False
    # The person has no address left on the site's domain: no link, no
    # preview and no certificate until they choose another domain.
    lost_domain: bool = False


MSG_HOST_OFFLINE = "Your host took your website offline. Ask them to put it back online."


# ---------------------------------------------------------------- database


@contextlib.contextmanager
def _db():
    db = auth.get_store()._connect()
    try:
        with db:
            yield db
    finally:
        db.close()


_COLUMNS = (
    "person_id, name, domain, live_version, offline, preview_token, allowed, "
    "offline_by_host, lost_domain"
)


def _site(row) -> Site:
    return Site(
        row[0], row[1], row[2], row[3], bool(row[4]), row[5], bool(row[6]),
        bool(row[7]), bool(row[8]),
    )


# A row with no name is not a site: the host stopped a person from turning a
# website on before they had one. get() and every list skip it.


def get(person_id: str) -> Site | None:
    _check_person(person_id)
    with _db() as db:
        row = db.execute(
            f"SELECT {_COLUMNS} FROM sites WHERE person_id=? AND name IS NOT NULL",
            (person_id,),
        ).fetchone()
    return _site(row) if row else None


def is_allowed(person_id: str) -> bool:
    """False when the host turned websites off for this person, site or not."""
    _check_person(person_id)
    with _db() as db:
        row = db.execute(
            "SELECT allowed FROM sites WHERE person_id=?", (person_id,)
        ).fetchone()
    return row is None or bool(row[0])


def _all_sites() -> list[Site]:
    with _db() as db:
        rows = db.execute(
            f"SELECT {_COLUMNS} FROM sites WHERE name IS NOT NULL"
        ).fetchall()
    return [_site(r) for r in rows]


def all_sites() -> list[Site]:
    """Every person's site, by host name."""
    return sorted(_all_sites(), key=lambda s: (s.domain, s.name))


def bare_owner(domain: str) -> str | None:
    """The person whose site shows on the bare domain, or None."""
    return dict(_bare_rows()).get(domain)


def _bare_rows() -> list[tuple[str, str]]:
    with _db() as db:
        return db.execute("SELECT domain, person_id FROM bare_domains").fetchall()


# ------------------------------------------------------------------- paths


def _check_person(person_id: str) -> None:
    if not isinstance(person_id, str) or not _PERSON_RE.match(person_id):
        raise SiteError("That person was not found.")


def _person_dir(person_id: str) -> Path:
    _check_person(person_id)
    return SITES_ROOT / "people" / person_id


def _version_dir(person_id: str, version: int) -> Path:
    return _person_dir(person_id) / "versions" / str(int(version))


def safe_path(person_id: str, area: Literal["draft", "uploads"], rel: str) -> Path:
    """Return the path of a file in a person's draft or uploads folder."""
    if area not in ("draft", "uploads"):
        raise SiteError("That folder does not exist.")
    if (
        not isinstance(rel, str)
        or len(rel) > 200
        or not PATH_RE.match(rel)
    ):
        raise SiteError(
            "File names use lower-case letters, digits, - _ and ., "
            "with at most 4 folders."
        )
    base = _person_dir(person_id) / area
    path = base / rel
    # Refuse a path that leaves the folder through a link that is already there.
    real_base = os.path.realpath(base)
    real_path = os.path.realpath(path)
    if os.path.commonpath([real_base, real_path]) != real_base:
        raise SiteError("That file name is not allowed.")
    return path


# ------------------------------------------------------------------- links


def _replace_link(link: Path, target: str) -> None:
    """Point link at target (a relative path) without a moment of absence."""
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f"{link.name}.tmp-{secrets.token_hex(6)}")
    os.symlink(target, tmp)
    try:
        os.replace(tmp, link)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _remove_link(link: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(link)


def _serving(site: Site) -> bool:
    return (
        site.live_version is not None and not site.offline and site.allowed
        and not site.lost_domain
    )


def _host_target(site: Site) -> str:
    return f"../people/{site.person_id}/versions/{site.live_version}"


def _name_target(site: Site) -> str | None:
    """Where the site's own host name links: its version, the placeholder,
    or nowhere (None) when the host stopped the site or its domain was lost."""
    if not site.allowed or site.lost_domain:
        return None
    if _serving(site):
        return _host_target(site)
    return PLACEHOLDER_TARGET


def _host_link(site: Site) -> Path:
    return SITES_ROOT / "hosts" / f"{site.name}.{site.domain}"


def _has_preview(site: Site) -> bool:
    return site.allowed and not site.lost_domain


def _preview_rel(site: Site) -> str:
    return f"{site.name}.{site.domain}/{site.preview_token}"


def _preview_target(site: Site) -> str:
    return f"../../people/{site.person_id}/draft"


def _preview_link(site: Site) -> Path:
    return SITES_ROOT / "previews" / _preview_rel(site)


def _remove_preview(site: Site) -> None:
    """Remove the site's preview link, and its host folder once empty."""
    link = _preview_link(site)
    _remove_link(link)
    with contextlib.suppress(OSError):
        link.parent.rmdir()


def _sync_site(site: Site) -> None:
    """Make the links under hosts/ for this person's site match the database."""
    link = _host_link(site)
    target = _name_target(site)
    if target is not None:
        _replace_link(link, target)
    else:
        _remove_link(link)
    if _has_preview(site):
        _replace_link(_preview_link(site), _preview_target(site))
    else:
        _remove_preview(site)
    for domain, owner in _bare_rows():
        if owner == site.person_id:
            _sync_bare(domain)


def _bare_serving(domain: str, site: Site | None) -> bool:
    """A bare domain shows a site only while that site is served and is on
    the same domain."""
    return site is not None and site.domain == domain and _serving(site)


def _sync_bare(domain: str) -> None:
    link = SITES_ROOT / "hosts" / domain
    owner = dict(_bare_rows()).get(domain)
    site = get(owner) if owner else None
    if _bare_serving(domain, site):
        _replace_link(link, _host_target(site))
    else:
        _remove_link(link)


def _write_placeholder() -> None:
    """Write the shared "Under construction" page fresh from the templates.

    The files go into a new folder, then the placeholder link is renamed onto
    it, so a visitor sees the old page or the new one, never a missing page.
    """
    folder = SITES_ROOT / f".placeholder-{secrets.token_hex(6)}"
    try:
        folder.mkdir()
        for name in ("index.html", "style.css"):
            shutil.copyfile(TEMPLATES / "placeholder" / name, folder / name)
        shutil.copyfile(POSTER, folder / "poster.webp")
        link = SITES_ROOT / "placeholder"
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        _replace_link(link, folder.name)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    for old in SITES_ROOT.glob(".placeholder-*"):
        if old.name != folder.name:
            shutil.rmtree(old, ignore_errors=True)


def rebuild_links() -> None:
    """Remake the placeholder and every link under hosts/ and previews/ from
    the database."""
    for sub in ("people", "hosts", "previews"):
        (SITES_ROOT / sub).mkdir(parents=True, exist_ok=True)
    with _lock:
        try:
            _write_placeholder()
        except OSError as err:
            log.warning("Placeholder page not written: %s", err)
        hosts: dict[str, str] = {}
        previews: dict[str, str] = {}
        sites = {s.person_id: s for s in _all_sites()}
        for site in sites.values():
            if _has_preview(site):
                previews[_preview_rel(site)] = _preview_target(site)
            target = _name_target(site)
            if target is not None:
                hosts[f"{site.name}.{site.domain}"] = target
        for domain, owner in _bare_rows():
            site = sites.get(owner)
            if _bare_serving(domain, site):
                hosts[domain] = _host_target(site)
        # Write first, then delete what is stale, so nothing a visitor can
        # reach goes missing in between.
        for name, target in hosts.items():
            _replace_link(SITES_ROOT / "hosts" / name, target)
        for token, target in previews.items():
            _replace_link(SITES_ROOT / "previews" / token, target)
        for entry in (SITES_ROOT / "hosts").iterdir():
            if entry.name not in hosts:
                _remove_link(entry)
        for entry in (SITES_ROOT / "previews").iterdir():
            if entry.is_dir() and not entry.is_symlink():
                for link in entry.iterdir():
                    if f"{entry.name}/{link.name}" not in previews:
                        _remove_link(link)
                with contextlib.suppress(OSError):
                    entry.rmdir()  # only when empty
            else:
                # A link straight under previews/ is from the first release.
                _remove_link(entry)
        # Folders left by a publish or zip import that stopped halfway.
        for pattern in ("*/.building-*", "*/draft.new-*", "*/draft.old-*"):
            for leftover in (SITES_ROOT / "people").glob(pattern):
                shutil.rmtree(leftover, ignore_errors=True)
        # A version folder with no database row comes from a failed publish.
        for site in sites.values():
            known = {n for n, _ in versions(site.person_id)}
            for folder in (_person_dir(site.person_id) / "versions").glob("*"):
                if folder.name.isdigit() and int(folder.name) not in known \
                        and int(folder.name) != site.live_version:
                    shutil.rmtree(folder, ignore_errors=True)


# ------------------------------------------------------------------- names


def _check_domain(domain: str, person_domains: list[str]) -> None:
    if (
        not isinstance(domain, str)
        or not _DOMAIN_RE.match(domain)
        or domain not in person_domains
    ):
        raise SiteError("Choose one of the domains you have an address on.")


def check_name(
    name: str, domain: str, person_id: str, mail_domains: list[str]
) -> None:
    """Raise SiteError when the name is bad, reserved or taken on the domain.

    mail_domains holds every domain on the server. A name whose host name
    equals one of them, or a bare domain, is refused.
    """
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SiteError(
            "A site name uses lower-case letters, digits and -, "
            "1 to 40 characters, and does not start or end with -."
        )
    if name in RESERVED:
        raise SiteError("That name is reserved. Choose another.")
    host = f"{name}.{domain}"
    with _db() as db:
        row = db.execute(
            "SELECT person_id FROM sites WHERE name=? AND domain=?", (name, domain)
        ).fetchone()
        bare = db.execute(
            "SELECT 1 FROM bare_domains WHERE domain=?", (host,)
        ).fetchone()
    if row and row[0] != person_id:
        raise SiteError("That name is already taken. Choose another.")
    if bare or host in mail_domains:
        raise SiteError("That name is already used for another address on this server.")


def host_allowed(hostname: str) -> bool:
    """True for a site name a person turned on, or a bare domain the host chose.

    Nothing is lower-cased here: a host name that is not already lower case
    gets no certificate.
    """
    if (
        not isinstance(hostname, str)
        or len(hostname) > 253
        or not _DOMAIN_RE.match(hostname)
    ):
        return False
    with _db() as db:
        row = db.execute(
            "SELECT 1 FROM bare_domains b JOIN sites s ON s.person_id=b.person_id "
            "WHERE b.domain=? AND s.allowed=1 AND s.lost_domain=0 AND s.name IS NOT NULL "
            "AND s.domain=b.domain",
            (hostname,),
        ).fetchone()
        if row:
            return True
        name, _, domain = hostname.partition(".")
        row = db.execute(
            "SELECT 1 FROM sites WHERE name=? AND domain=? AND allowed=1 "
            "AND lost_domain=0",
            (name, domain),
        ).fetchone()
    return row is not None


# ---------------------------------------------------------------- site life

def replace_file(path: Path, data: bytes) -> None:
    """Write data to path through a new file in the same folder.

    Draft files can share their disk copy with published versions (hard
    links), so a draft file is never changed in place: it is replaced. The
    new file never follows a link.
    """
    tmp = path.with_name(f".tmp-{secrets.token_hex(6)}")
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _write_starter(person_id: str, display_name: str) -> None:
    """Write the first draft: the poster page with the person's name."""
    draft = _person_dir(person_id) / "draft"
    starter = TEMPLATES / "starter"
    heading = html.escape(display_name.strip() or "My site")
    page = (starter / "index.html").read_text(encoding="utf-8")
    replace_file(draft / "index.html", page.replace("{{name}}", heading).encode("utf-8"))
    replace_file(draft / "style.css", (starter / "style.css").read_bytes())
    replace_file(draft / "poster.webp", POSTER.read_bytes())


def turn_on(
    person_id: str, name: str, domain: str, display_name: str,
    person_domains: list[str], mail_domains: list[str],
) -> Site:
    with _lock:
        if get(person_id) is not None:
            raise SiteError("You already have a website.")
        if not is_allowed(person_id):
            raise SiteError(MSG_FORBIDDEN)
        _check_domain(domain, person_domains)
        check_name(name, domain, person_id, mail_domains)
        person = _person_dir(person_id)
        for sub in ("draft", "uploads", "versions"):
            (person / sub).mkdir(parents=True, exist_ok=True)
        _write_starter(person_id, display_name)
        token = secrets.token_urlsafe(24)
        try:
            with _db() as db:
                # A nameless row (left by the host) is filled in, never doubled.
                filled = db.execute(
                    "UPDATE sites SET name=?, domain=?, live_version=NULL, offline=0, "
                    "offline_by_host=0, lost_domain=0, preview_token=? WHERE person_id=? AND name IS NULL AND allowed=1",
                    (name, domain, token, person_id),
                ).rowcount
                if not filled:
                    db.execute(
                        "INSERT INTO sites (person_id, name, domain, live_version, "
                        "offline, preview_token, allowed) VALUES (?, ?, ?, NULL, 0, ?, 1)",
                        (person_id, name, domain, token),
                    )
        except sqlite3.IntegrityError:
            raise SiteError("That name is already taken. Choose another.") from None
        site = get(person_id)
        _sync_site(site)
        return site


def rename(
    person_id: str, name: str, domain: str, person_domains: list[str],
    mail_domains: list[str],
) -> Site:
    with _lock:
        old = get(person_id)
        if old is None:
            raise SiteError("You have no website yet.")
        _check_domain(domain, person_domains)
        if (name, domain) == (old.name, old.domain):
            return old
        check_name(name, domain, person_id, mail_domains)
        token = secrets.token_urlsafe(24)
        try:
            with _db() as db:
                db.execute(
                    "UPDATE sites SET name=?, domain=?, preview_token=?, lost_domain=0 "
                    "WHERE person_id=?",
                    (name, domain, token, person_id),
                )
        except sqlite3.IntegrityError:
            raise SiteError("That name is already taken. Choose another.") from None
        # A bare domain the site has left no longer shows it.
        left = [d for d, owner in _bare_rows() if owner == person_id and d != domain]
        with _db() as db:
            db.execute(
                "DELETE FROM bare_domains WHERE person_id=? AND domain<>?",
                (person_id, domain),
            )
        for bare in left:
            _remove_link(SITES_ROOT / "hosts" / bare)
        new = get(person_id)
        _sync_site(new)  # new links first
        _remove_link(_host_link(old))
        _remove_preview(old)
        return new


def set_offline(person_id: str, offline: bool, by_host: bool = False) -> None:
    """Take the site offline or put it online.

    The host's offline also gives the site a new preview link, so the old one
    stops at once, and only the host can put the site back online. The caller
    checks that the person still has an address on the site's domain before
    putting it online.
    """
    with _lock:
        site = _require(person_id)
        if not offline and site.offline_by_host and not by_host:
            raise SiteError(MSG_HOST_OFFLINE)
        if by_host:
            from_host = offline
        else:
            from_host = site.offline_by_host and offline
        token = (
            secrets.token_urlsafe(24) if by_host and offline else site.preview_token
        )
        with _db() as db:
            db.execute(
                "UPDATE sites SET offline=?, offline_by_host=?, preview_token=? "
                "WHERE person_id=?",
                (int(offline), int(from_host), token, person_id),
            )
        new = dataclasses.replace(
            site, offline=bool(offline), offline_by_host=from_host,
            preview_token=token,
        )
        if token != site.preview_token:
            _remove_preview(site)
        _sync_site(new)


def sync_domain(
    person_id: str, person_domains: list[str] | set[str], restore: bool = True
) -> None:
    """Match the site to the domains the person has an address on.

    With no address left on the site's domain, the site loses its links and
    preview, gets a new preview token, and its name gets no certificate.
    Whether it is offline does not change. When the address comes back, or
    the person moves the site to another domain, it returns as it was.

    With restore False only the loss is applied. Page views use that: their
    addresses can be older than a change the host just saved.
    """
    with _lock:
        site = get(person_id)
        if site is None:
            return
        lost = site.domain not in person_domains
        if lost == site.lost_domain or (not lost and not restore):
            return
        token = secrets.token_urlsafe(24) if lost else site.preview_token
        with _db() as db:
            db.execute(
                "UPDATE sites SET lost_domain=?, preview_token=? WHERE person_id=?",
                (int(lost), token, person_id),
            )
        if lost:
            _remove_preview(site)
        _sync_site(dataclasses.replace(site, lost_domain=lost, preview_token=token))


def set_allowed(person_id: str, allowed: bool) -> None:
    """Host only. Not allowed also takes the site offline.

    Works before the person has a site: not allowed then stores a row with
    no name, which turn_on refuses; allowed again removes that row.
    """
    with _lock:
        site = get(person_id)
        if site is None:
            with _db() as db:
                if allowed:
                    db.execute(
                        "DELETE FROM sites WHERE person_id=? AND name IS NULL",
                        (person_id,),
                    )
                else:
                    db.execute(
                        "INSERT INTO sites (person_id, name, domain, live_version, "
                        "offline, preview_token, allowed) VALUES (?, NULL, NULL, NULL, 1, NULL, 0) "
                        "ON CONFLICT(person_id) DO UPDATE SET allowed=0, offline=1",
                        (person_id,),
                    )
            return
        offline = site.offline or not allowed
        with _db() as db:
            db.execute(
                "UPDATE sites SET allowed=?, offline=? WHERE person_id=?",
                (1 if allowed else 0, 1 if offline else 0, person_id),
            )
        _sync_site(dataclasses.replace(site, allowed=bool(allowed), offline=offline))


def set_bare_domain(domain: str, person_id: str | None) -> None:
    if not isinstance(domain, str) or not _DOMAIN_RE.match(domain):
        raise SiteError("That domain is not valid.")
    with _lock:
        with _db() as db:
            if person_id is None:
                db.execute("DELETE FROM bare_domains WHERE domain=?", (domain,))
            else:
                _check_person(person_id)
                clash = db.execute(
                    "SELECT 1 FROM sites WHERE name || '.' || domain = ?", (domain,)
                ).fetchone()
                if clash:
                    raise SiteError(
                        "A person's site already uses that host name."
                    )
                db.execute(
                    "INSERT INTO bare_domains (domain, person_id) VALUES (?, ?) "
                    "ON CONFLICT(domain) DO UPDATE SET person_id=excluded.person_id",
                    (domain, person_id),
                )
        _sync_bare(domain)


def remove(person_id: str) -> None:
    """Delete a person's site and files. The host calls this when deleting a person."""
    with _lock:
        site = get(person_id)
        if site is not None:
            _remove_link(_host_link(site))
            _remove_preview(site)
        bare = [d for d, owner in _bare_rows() if owner == person_id]
        with _db() as db:
            db.execute("DELETE FROM bare_domains WHERE person_id=?", (person_id,))
            db.execute("DELETE FROM site_versions WHERE person_id=?", (person_id,))
            db.execute("DELETE FROM sites WHERE person_id=?", (person_id,))
            # The builder's conversation, run and cap go too. Spending
            # records stay for the host's accounts.
            db.execute("DELETE FROM builder_messages WHERE person_id=?", (person_id,))
            db.execute("DELETE FROM builder_runs WHERE person_id=?", (person_id,))
            db.execute("DELETE FROM builder_caps WHERE person_id=?", (person_id,))
        for domain in bare:
            _remove_link(SITES_ROOT / "hosts" / domain)
        shutil.rmtree(_person_dir(person_id), ignore_errors=True)


def _require(person_id: str) -> Site:
    site = get(person_id)
    if site is None:
        raise SiteError("You have no website yet.")
    return site


# ---------------------------------------------------------------- storage


def usage_bytes(person_id: str, exclude: tuple[Path, ...] = ()) -> int:
    """Bytes a person's folder uses, with each file on disk counted once.

    Folders in exclude are left out. A file they share with a folder that is
    counted (a hard link) still counts once.
    """
    skip = {os.path.normpath(p) for p in exclude}
    seen: set[tuple[int, int]] = set()
    total = 0
    for root, dirs, files in os.walk(_person_dir(person_id), followlinks=False):
        dirs[:] = [d for d in dirs if os.path.normpath(os.path.join(root, d)) not in skip]
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += st.st_size
    return total


def storage_limit(person_id: str) -> int:
    _check_person(person_id)
    with _db() as db:
        row = db.execute(
            "SELECT storage_mb FROM sites WHERE person_id=?", (person_id,)
        ).fetchone()
    mb = row[0] if row and row[0] is not None else DEFAULT_STORAGE_MB
    return int(mb) * 1024 * 1024


def own_storage_mb(person_id: str) -> int | None:
    """The limit the host set for this person only, or None for the default."""
    _check_person(person_id)
    with _db() as db:
        row = db.execute(
            "SELECT storage_mb FROM sites WHERE person_id=?", (person_id,)
        ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def set_storage_limit(person_id: str, mb: int | None) -> None:
    """Set one person's limit in MB, or None for the default. Needs a site."""
    with _lock:
        _require(person_id)
        if mb is not None and (not isinstance(mb, int) or mb < 1):
            raise SiteError("The limit must be a whole number of MB, at least 1.")
        with _db() as db:
            db.execute("UPDATE sites SET storage_mb=? WHERE person_id=?", (mb, person_id))


# ---------------------------------------------------------------- versions


def versions(person_id: str) -> list[tuple[int, int]]:
    """Return (number, published epoch) pairs, newest first."""
    _check_person(person_id)
    with _db() as db:
        rows = db.execute(
            "SELECT version, published_at FROM site_versions "
            "WHERE person_id=? ORDER BY version DESC",
            (person_id,),
        ).fetchall()
    return [(r[0], r[1]) for r in rows]


def _next_number(person_id: str) -> int:
    with _db() as db:
        row = db.execute(
            "SELECT MAX(version) FROM site_versions WHERE person_id=?", (person_id,)
        ).fetchone()
    highest = row[0] or 0
    for folder in (_person_dir(person_id) / "versions").glob("*"):
        if folder.name.isdigit():
            highest = max(highest, int(folder.name))
    return highest + 1


def _kind(path: Path) -> str | None:
    """"file", "dir" or None. A link or anything else is None (never followed)."""
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return None
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "dir"
    return None


def _link_tree(src: Path, dst: Path) -> None:
    """Hard-link every file in src into a new folder dst.

    The copy uses no extra space. That is safe because nothing changes a
    site file in place: the draft's writers replace a file with a new one,
    and versions never change. Only regular files and folders are linked. A
    link, or anything else, is skipped and never followed, so no site file
    is ever a link.
    """
    dst.mkdir(parents=True)
    for root, dirs, files in os.walk(src, followlinks=False):
        rel = Path(root).relative_to(src)
        for d in list(dirs):
            if _kind(Path(root) / d) != "dir":
                dirs.remove(d)
                continue
            (dst / rel / d).mkdir(parents=True, exist_ok=True)
        for f in files:
            source = Path(root) / f
            if _kind(source) != "file":
                continue
            os.link(source, dst / rel / f, follow_symlinks=False)


def _go_live(person_id: str, number: int, new_token: bool) -> None:
    """Record the version, make it live and move the links."""
    old = _require(person_id)
    token = secrets.token_urlsafe(24) if new_token else old.preview_token
    try:
        with _db() as db:
            db.execute(
                "INSERT INTO site_versions (person_id, version, published_at) VALUES (?, ?, ?)",
                (person_id, number, int(time.time())),
            )
            db.execute(
                "UPDATE sites SET live_version=?, preview_token=? WHERE person_id=?",
                (number, token, person_id),
            )
    except BaseException:
        shutil.rmtree(_version_dir(person_id, number), ignore_errors=True)
        raise
    _sync_site(_require(person_id))
    if token != old.preview_token:
        _remove_preview(old)
    _prune(person_id)


def _prune(person_id: str) -> None:
    """Delete versions beyond the newest 20, never the live one."""
    site = _require(person_id)
    for number, _at in versions(person_id)[KEEP_VERSIONS:]:
        if number == site.live_version:
            continue
        with _db() as db:
            db.execute(
                "DELETE FROM site_versions WHERE person_id=? AND version=?",
                (person_id, number),
            )
        shutil.rmtree(_version_dir(person_id, number), ignore_errors=True)


LIMIT_ADVICE = "Delete some photos, or ask your host to raise your limit."


def limit_message(person_id: str) -> str:
    mb = storage_limit(person_id) // (1024 * 1024)
    return f"This would pass your storage limit of {mb} MB. {LIMIT_ADVICE}"


def publish(person_id: str) -> int:
    """Link the draft into a new version and make it live. Return its number."""
    with _lock:
        _require(person_id)
        person = _person_dir(person_id)
        number = _next_number(person_id)
        # Versions beyond the newest 20 go once the new one is live, so they
        # do not count against the limit.
        leaving = tuple(
            _version_dir(person_id, n) for n, _at in versions(person_id)[KEEP_VERSIONS - 1:]
        )
        building = person / f".building-{secrets.token_hex(6)}"
        try:
            _link_tree(person / "draft", building)
            if usage_bytes(person_id, exclude=leaving) > storage_limit(person_id):
                raise SiteError(limit_message(person_id))
            (person / "versions").mkdir(exist_ok=True)
            os.rename(building, _version_dir(person_id, number))
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
        _go_live(person_id, number, new_token=True)
        return number


def put_back(person_id: str, version: int) -> int:
    """Make an earlier version live again, as a new version on top."""
    with _lock:
        _require(person_id)
        if version not in [n for n, _ in versions(person_id)]:
            raise SiteError("That version no longer exists.")
        person = _person_dir(person_id)
        number = _next_number(person_id)
        building = person / f".building-{secrets.token_hex(6)}"
        try:
            _link_tree(_version_dir(person_id, version), building)
            os.rename(building, _version_dir(person_id, number))
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
        _go_live(person_id, number, new_token=False)
        return number
