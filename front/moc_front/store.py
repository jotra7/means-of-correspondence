"""SQLite store.

Holds only what the front owns: the host password hash, the setup code hash,
invite links, reported delivery failures, linked sign-ins, attempts,
websites and the website builder's caps, spending and conversations.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time

INVITE_DAYS = 7


class Store:
    def __init__(self, path: str):
        self.path = path
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS invites (token_hash TEXT PRIMARY KEY, "
                "person_id TEXT, created_at INTEGER, expires_at INTEGER, used_at INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS reported_failures "
                "(email_id TEXT PRIMARY KEY, reported_at INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS login_failures (client TEXT, at INTEGER)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS login_failures_client ON login_failures (client)"
            )

            db.execute(
                "CREATE TABLE IF NOT EXISTS member_links (link_hash TEXT PRIMARY KEY, "
                "person_id TEXT NOT NULL, expires_at INTEGER NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS sites (person_id TEXT PRIMARY KEY, "
                "name TEXT, domain TEXT, live_version INTEGER, "
                "offline INTEGER DEFAULT 0, preview_token TEXT, "
                "allowed INTEGER DEFAULT 1, storage_mb INTEGER, "
                "offline_by_host INTEGER DEFAULT 0, lost_domain INTEGER DEFAULT 0)"
            )
            # Columns added after the first release of websites.
            have = {row[1] for row in db.execute("PRAGMA table_info(sites)")}
            for column in ("offline_by_host", "lost_domain"):
                if column not in have:
                    db.execute(
                        f"ALTER TABLE sites ADD COLUMN {column} INTEGER DEFAULT 0"
                    )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS sites_name_domain "
                "ON sites (name, domain)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS site_versions (person_id TEXT, "
                "version INTEGER, published_at INTEGER, "
                "PRIMARY KEY (person_id, version))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS bare_domains "
                "(domain TEXT PRIMARY KEY, person_id TEXT)"
            )
            # The website builder: caps, spending, conversation and runs.
            db.execute(
                "CREATE TABLE IF NOT EXISTS builder_caps "
                "(person_id TEXT PRIMARY KEY, cents INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS builder_spend (person_id TEXT, "
                "at INTEGER, model TEXT, prompt_tokens INTEGER, "
                "completion_tokens INTEGER, cost_microdollars INTEGER)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS builder_spend_person_at "
                "ON builder_spend (person_id, at)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS builder_messages (id INTEGER PRIMARY KEY, "
                "person_id TEXT, at INTEGER, role TEXT, content TEXT)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS builder_messages_person "
                "ON builder_messages (person_id, id)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS builder_runs (person_id TEXT PRIMARY KEY, "
                "state TEXT, started_at INTEGER, message TEXT)"
            )

    def new_link(self, person_id: str, lifetime: int) -> str:
        link = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._connect() as db:
            db.execute("DELETE FROM member_links WHERE expires_at <= ?", (now,))
            db.execute(
                "INSERT INTO member_links VALUES (?, ?, ?)",
                (hashlib.sha256(link.encode()).hexdigest(), person_id, now + lifetime),
            )
        return link

    def link_active(self, link: str, person_id: str) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM member_links WHERE link_hash=? AND person_id=? AND expires_at>?",
                (hashlib.sha256(link.encode()).hexdigest(), person_id, int(time.time())),
            ).fetchone() is not None

    def revoke_link(self, link: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM member_links WHERE link_hash=?",
                       (hashlib.sha256(link.encode()).hexdigest(),))

    def revoke_person(self, person_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM member_links WHERE person_id=?", (person_id,))

    def _connect(self) -> sqlite3.Connection:
        # Python's default isolation level opens a transaction before each
        # write; "with" commits it.
        return sqlite3.connect(self.path, timeout=10)

    def get(self, key: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delete(self, key: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM settings WHERE key = ?", (key,))

    def claim_host(self, password_hash: str, setup_code_key: str) -> bool:
        """Set the host password and delete the setup code in one step.

        Returns False when a host password already exists, so two people
        submitting the right code at once cannot both succeed.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT 1 FROM settings WHERE key = 'host_password_hash'"
            ).fetchone()
            if row:
                return False
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('host_password_hash', ?)",
                (password_hash,),
            )
            db.execute("DELETE FROM settings WHERE key = ?", (setup_code_key,))
        return True

    def reset_host(self, host_password_key: str, setup_code_key: str, code_hash: str) -> None:
        """Delete the host password and store a new setup code, in one step."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM settings WHERE key = ?", (host_password_key,))
            db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (setup_code_key, code_hash),
            )

    # ---- invites ----

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def add_invite(self, person_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._connect() as db:
            db.execute(
                "INSERT INTO invites (token_hash, person_id, created_at, expires_at, used_at) "
                "VALUES (?, ?, ?, ?, NULL)",
                (self._hash_token(token), person_id, now, now + INVITE_DAYS * 86400),
            )
        return token

    def invite_person(self, token: str) -> str | None:
        """The person a usable invite link belongs to, without using it up."""
        with self._connect() as db:
            row = db.execute(
                "SELECT person_id FROM invites WHERE token_hash = ? "
                "AND used_at IS NULL AND expires_at > ?",
                (self._hash_token(token), int(time.time())),
            ).fetchone()
        return row[0] if row else None

    def take_invite(self, token: str) -> str | None:
        now = int(time.time())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT person_id FROM invites WHERE token_hash = ? "
                "AND used_at IS NULL AND expires_at > ?",
                (self._hash_token(token), now),
            ).fetchone()
            if not row:
                return None
            db.execute(
                "UPDATE invites SET used_at = ? WHERE token_hash = ?",
                (now, self._hash_token(token)),
            )
        return row[0]

    def pending_invite(self, person_id: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM invites WHERE person_id = ? AND used_at IS NULL "
                "AND expires_at > ?",
                (person_id, int(time.time())),
            ).fetchone()
        return row is not None

    def drop_invites(self, person_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM invites WHERE person_id = ?", (person_id,))

    # ---- reported delivery failures ----

    def was_reported(self, email_id: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM reported_failures WHERE email_id = ?", (email_id,)
            ).fetchone()
        return row is not None

    def mark_reported(self, email_id: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO reported_failures (email_id, reported_at) "
                "VALUES (?, ?)",
                (email_id, int(time.time())),
            )

    # ---- login failures ----

    def reserve_attempt(self, client: str, window: int, limit: int) -> int | None:
        """Reserve one sign-in attempt for a client, before the password is checked.

        In one BEGIN IMMEDIATE transaction: delete rows older than `window`
        seconds, count this client's rows, and if fewer than `limit`, insert a
        row and return its id. Return None when the client is at the limit.
        The caller keeps the row when the attempt fails and calls
        release_attempt(id) when it succeeds. Because the row exists before the
        slow password check, parallel requests cannot all pass the count.
        """
        now = int(time.time())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_failures WHERE at < ?", (now - window,))
            count = db.execute(
                "SELECT COUNT(*) FROM login_failures WHERE client = ?", (client,)
            ).fetchone()[0]
            if count >= limit:
                return None
            cur = db.execute(
                "INSERT INTO login_failures (client, at) VALUES (?, ?)", (client, now)
            )
            return cur.lastrowid

    def release_attempt(self, attempt_id: int) -> None:
        """Remove a reserved attempt after a successful sign-in."""
        with self._connect() as db:
            db.execute("DELETE FROM login_failures WHERE rowid = ?", (attempt_id,))
