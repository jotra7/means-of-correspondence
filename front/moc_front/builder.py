"""The website builder: a small assistant that edits one person's draft.

The host turns it on by saving an OpenRouter key and a model. A person sends
a message from their page; start_run checks the limits and starts a
background thread. The thread talks to OpenRouter and lets the model call a
few tools. Each tool works only in that person's draft and uploads folders,
always through sites.safe_path, and never creates or follows a link.

Spending: every OpenRouter answer's cost is stored in microdollars (one
millionth of a dollar). Before each request the person's month total is
checked against their cap, so a run can pass the cap by at most one request,
and max_tokens bounds that request. A valid answer without a cost is charged
as the rest of the cap, so the cap still holds. A request that may have been
billed but gave no usable answer (a read timeout, a dropped connection, a
body that does not parse or carries an error) is charged an estimate from the
model's prices; a request that was never sent is charged nothing.

Nothing from OpenRouter's error bodies reaches a page or the log, and the key
is never logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import auth, sites, uploads
from .sites import SERVED_TYPES, SiteError

log = logging.getLogger(__name__)

# The provider address. MOC_OPENROUTER_BASE points it at another
# OpenAI-compatible endpoint with the same API.
API_BASE = os.environ.get("MOC_OPENROUTER_BASE", "https://openrouter.ai/api/v1").rstrip("/")

# Claude Haiku 5.5: cheap ($0.10 in, $0.50 out per million tokens on
# 2026-12-21), supports tool calls on OpenRouter and writes clean HTML and
# CSS. Checked against https://openrouter.ai/api/v1/models on 2026-12-21.
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"

KEY_SETTING = "openrouter_api_key"
MODEL_SETTING = "builder_model"
CAP_SETTING = "builder_cap_cents"
DEFAULT_CAP_CENTS = 200

MAX_TOOL_CALLS = 25
MAX_RUNNING = 3
MAX_TOKENS = 8000
REQUEST_TIMEOUT = 120
HISTORY_MESSAGES = 20
# A run still marked working after this long is treated as stopped.
STALE_RUN_SECONDS = 60 * 60
MAX_WRITE_BYTES = 200 * 1024
MAX_MESSAGE_CHARS = 4000
TEXT_TYPES = frozenset({".html", ".css", ".txt", ".svg"})
MICRODOLLARS_PER_CENT = 10_000

FORBIDDEN = re.compile(r"(?i)<script|\bon[a-z]+\s*=|javascript:")

MSG_RESTARTED = "The server restarted. Your draft keeps what was written."
MSG_STALE = "The assistant stopped. Your draft keeps what was written."
MSG_NO_ANSWER = "The assistant did not answer. Try again in a minute."
MSG_BUSY = "The assistant is already working on your site. Wait for it to finish."
MSG_FULL = "The assistant is busy with other people. Try again in a minute."
MSG_OFF = "The assistant is not turned on on this server."
MSG_NO_SITE = "Turn on your website first."
MSG_EMPTY = "Write what you would like the assistant to do."
MSG_LONG = f"Keep your message under {MAX_MESSAGE_CHARS:,} characters."
MSG_BROKEN = "Something went wrong. Your draft keeps what was written."
MSG_TOO_MANY = (
    f"I stopped after {MAX_TOOL_CALLS} changes. Look at the preview, "
    "and ask me to continue if there is more to do."
)
HOST_FALLBACK = "the person who runs this server"

SYSTEM_PROMPT = """\
You build and edit one person's personal website. You work only through the \
tools you are given. Each tool works in that person's draft folder.

Rules for the site:
- Static HTML and CSS only. No JavaScript: no <script> tags, no on...= event \
attributes, no javascript: links. They are refused and would not work.
- No forms. Nothing on the site can send data anywhere.
- Relative links only, such as "about.html" or "photos/garden.jpg". Never \
start a link with "/" or a domain name: the preview lives under a sub-path.
- One index.html at the top of the draft is the front page. Keep it.
- Accessible markup: a lang attribute, one h1 per page, headings in order, \
alt text on every image, enough color contrast, and a layout that works on a \
phone.
- Use only the person's uploaded photos. Put a photo into the site with \
copy_upload, then link to it. Do not link to images or fonts on other sites.
- File names use lower-case letters, digits, - _ and ., with at most 4 \
folders.

Read a file before you change it. Make the change the person asked for, and \
keep the rest of their site as it is.

When you finish, reply to the person in one or two plain sentences that say \
what you changed. Do not show code in the reply.
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List the files in the draft, with their sizes.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from the draft.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "For example index.html"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Create or replace a text file (.html, .css, .txt or .svg) in "
                "the draft, at most 200 KB."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Delete a file from the draft.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_uploads",
            "description": "List the person's uploaded photos with sizes and pixel dimensions.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "copy_upload",
            "description": (
                "Copy an uploaded photo into the draft, so a page can show it. "
                "Keep the same file extension."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The upload's name"},
                    "path": {"type": "string", "description": "Where it goes, for example photos/garden.jpg"},
                },
                "required": ["name", "path"],
            },
        },
    },
]


class BuilderError(Exception):
    """The message is page text for the person."""


class _Stop(Exception):
    """Ends a run with a state and a message for the person."""

    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state
        self.message = message


# ---------------------------------------------------------------- database


@contextlib.contextmanager
def _db():
    db = auth.get_store()._connect()
    try:
        with db:
            yield db
    finally:
        db.close()


def _month_bounds(month: str | None = None) -> tuple[int, int]:
    """Start and end epochs of a calendar month in UTC (YYYY-MM)."""
    if month is None:
        now = datetime.now(timezone.utc)
        year, mon = now.year, now.month
    else:
        if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
            raise ValueError("month must be YYYY-MM")
        year, mon = int(month[:4]), int(month[5:])
        if not 1 <= mon <= 12:
            raise ValueError("month must be YYYY-MM")
    start = datetime(year, mon, 1, tzinfo=timezone.utc)
    end = datetime(year + (mon == 12), 1 if mon == 12 else mon + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)


def _limit_message() -> str:
    now = datetime.now(timezone.utc)
    nxt = datetime(now.year + (now.month == 12), 1 if now.month == 12 else now.month + 1, 1)
    return (
        "You have reached this month's limit. "
        f"It resets on {_MONTHS[nxt.month - 1]} 1."
    )


def is_on() -> bool:
    store = auth.get_store()
    return bool(store.get(KEY_SETTING)) and bool(store.get(MODEL_SETTING))


def _default_cap() -> int:
    raw = auth.get_store().get(CAP_SETTING)
    try:
        return int(raw) if raw is not None else DEFAULT_CAP_CENTS
    except ValueError:
        return DEFAULT_CAP_CENTS


def default_cap_cents() -> int:
    """The server's monthly cap per person, in cents."""
    return _default_cap()


def own_cap_cents(person_id: str) -> int | None:
    """The cap the host set for this person only, or None for the default."""
    with _db() as db:
        row = db.execute(
            "SELECT cents FROM builder_caps WHERE person_id=?", (person_id,)
        ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def cap_cents(person_id: str) -> int:
    with _db() as db:
        row = db.execute(
            "SELECT cents FROM builder_caps WHERE person_id=?", (person_id,)
        ).fetchone()
    if row and row[0] is not None:
        return int(row[0])
    return _default_cap()


def set_cap(person_id: str, cents: int | None) -> None:
    """Set one person's monthly cap in cents, or None for the server default."""
    with _db() as db:
        if cents is None:
            db.execute("DELETE FROM builder_caps WHERE person_id=?", (person_id,))
            return
        if not isinstance(cents, int) or isinstance(cents, bool) or cents < 0:
            raise BuilderError("The cap must be a whole number of cents, 0 or more.")
        db.execute(
            "INSERT INTO builder_caps (person_id, cents) VALUES (?, ?) "
            "ON CONFLICT(person_id) DO UPDATE SET cents=excluded.cents",
            (person_id, cents),
        )


def spent_microdollars(person_id: str, month: str | None = None) -> int:
    start, end = _month_bounds(month)
    with _db() as db:
        row = db.execute(
            "SELECT COALESCE(SUM(cost_microdollars), 0) FROM builder_spend "
            "WHERE person_id=? AND at>=? AND at<?",
            (person_id, start, end),
        ).fetchone()
    return int(row[0])


def month_totals() -> dict[str, int]:
    start, end = _month_bounds()
    with _db() as db:
        rows = db.execute(
            "SELECT person_id, SUM(cost_microdollars) FROM builder_spend "
            "WHERE at>=? AND at<? GROUP BY person_id",
            (start, end),
        ).fetchall()
    return {r[0]: int(r[1] or 0) for r in rows}


def _cap_reached(person_id: str) -> bool:
    return spent_microdollars(person_id) >= cap_cents(person_id) * MICRODOLLARS_PER_CENT


def _cap_remaining(person_id: str) -> int:
    remaining = cap_cents(person_id) * MICRODOLLARS_PER_CENT - spent_microdollars(person_id)
    return max(remaining, 0)


def _insert_spend(
    person_id: str, model: str, prompt_tokens: int, completion_tokens: int, micro: int
) -> None:
    with _db() as db:
        db.execute(
            "INSERT INTO builder_spend (person_id, at, model, prompt_tokens, "
            "completion_tokens, cost_microdollars) VALUES (?, ?, ?, ?, ?, ?)",
            (person_id, int(time.time()), model, prompt_tokens, completion_tokens, micro),
        )


def _record_spend(person_id: str, model: str, usage: object) -> None:
    """Record a valid answer's cost. No cost: charge the rest of the cap."""
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
        micro = round(cost * 1_000_000)
    else:
        micro = _cap_remaining(person_id)

    def _tokens(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    _insert_spend(person_id, model, _tokens("prompt_tokens"), _tokens("completion_tokens"), micro)


# Model prices (dollars per token), read from the public model list and kept
# for 24 hours: {model: (read at, prompt price, completion price)}.
_PRICES: dict[str, tuple[float, float, float]] = {}
_PRICES_LOCK = threading.Lock()
PRICE_SECONDS = 24 * 60 * 60


def _model_prices(model: str) -> tuple[float, float] | None:
    now = time.time()
    with _PRICES_LOCK:
        cached = _PRICES.get(model)
    if cached and now - cached[0] < PRICE_SECONDS:
        return cached[1], cached[2]
    try:
        resp = httpx.get(f"{API_BASE}/models", timeout=10)
        if resp.status_code != 200:
            return None
        for entry in resp.json().get("data") or []:
            if isinstance(entry, dict) and entry.get("id") == model:
                pricing = entry.get("pricing") or {}
                prompt = float(pricing["prompt"])
                completion = float(pricing["completion"])
                if prompt < 0 or completion < 0:
                    return None
                with _PRICES_LOCK:
                    _PRICES[model] = (now, prompt, completion)
                return prompt, completion
    except Exception:  # noqa: BLE001 - no prices means the cap's remainder
        return None
    return None


def _charge_estimate(person_id: str, model: str, messages: list[dict]) -> None:
    """Charge a request that may have been billed but returned no cost.

    Estimate: the request's characters / 4 at the prompt price, plus a full
    max_tokens answer at the completion price. Without prices, the rest of
    the cap.
    """
    prices = _model_prices(model)
    prompt_tokens = len(json.dumps(messages)) // 4
    if prices is None:
        micro = _cap_remaining(person_id)
    else:
        dollars = prompt_tokens * prices[0] + MAX_TOKENS * prices[1]
        micro = round(dollars * 1_000_000)
    _insert_spend(person_id, model, prompt_tokens, MAX_TOKENS, micro)


def key_status() -> dict | None:
    """The key's OpenRouter limit and usage, or None on any failure."""
    key = auth.get_store().get(KEY_SETTING)
    if not key:
        return None
    try:
        resp = httpx.get(
            f"{API_BASE}/key",
            headers={"Authorization": f"Bearer {key}"},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        data = resp.json().get("data")
        if not isinstance(data, dict):
            return None
        return {k: data.get(k) for k in ("limit", "limit_remaining", "limit_reset", "usage")}
    except Exception:  # noqa: BLE001 - any failure shows as "not known"
        return None


# -------------------------------------------------------------- runs, history


def _stale_before() -> int:
    return int(time.time()) - STALE_RUN_SECONDS


def run_state(person_id: str) -> tuple[str, str]:
    """(state, message). With no run yet, ("done", "")."""
    with _db() as db:
        row = db.execute(
            "SELECT state, message, started_at FROM builder_runs WHERE person_id=?",
            (person_id,),
        ).fetchone()
    if not row:
        return ("done", "")
    if row[0] == "working" and (row[2] or 0) < _stale_before():
        return ("stopped", MSG_STALE)
    return (row[0], row[1] or "")


def _working(db, person_id: str) -> bool:
    """True while the person has a run marked working that is not stale."""
    row = db.execute(
        "SELECT 1 FROM builder_runs WHERE person_id=? AND state='working' "
        "AND started_at>=?",
        (person_id, _stale_before()),
    ).fetchone()
    return row is not None


def _set_run(person_id: str, state: str, message: str, started: int) -> None:
    """End the run that started at started. A newer run is left alone."""
    with _db() as db:
        db.execute(
            "UPDATE builder_runs SET state=?, message=? WHERE person_id=? AND started_at=?",
            (state, message, person_id, started),
        )


def history(person_id: str, limit: int = 20) -> list[tuple[str, str]]:
    """The last messages, oldest first, as (role, content). Role is user or assistant."""
    with _db() as db:
        rows = db.execute(
            "SELECT role, content FROM builder_messages WHERE person_id=? "
            "ORDER BY id DESC LIMIT ?",
            (person_id, int(limit)),
        ).fetchall()
    return [(r[0], r[1]) for r in reversed(rows)]


def _save_message(person_id: str, role: str, content: str) -> None:
    with _db() as db:
        db.execute(
            "INSERT INTO builder_messages (person_id, at, role, content) VALUES (?, ?, ?, ?)",
            (person_id, int(time.time()), role, content),
        )


def clear(person_id: str) -> None:
    """Forget the conversation. Spending records stay."""
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        if _working(db, person_id):
            raise BuilderError(MSG_BUSY)
        db.execute("DELETE FROM builder_messages WHERE person_id=?", (person_id,))
        db.execute("DELETE FROM builder_runs WHERE person_id=?", (person_id,))


def mark_interrupted() -> None:
    """At startup: no thread survives a restart, so no run is still working."""
    with _db() as db:
        db.execute(
            "UPDATE builder_runs SET state='stopped', message=? WHERE state='working'",
            (MSG_RESTARTED,),
        )


def start_run(person_id: str, display_name: str, text: str) -> None:
    """Check the limits, mark the run as working and start it in a thread."""
    if not is_on():
        raise BuilderError(MSG_OFF)
    try:
        site = sites.get(person_id)
        if site is None:
            raise BuilderError(MSG_NO_SITE)
        if not site.allowed:
            raise BuilderError(sites.MSG_FORBIDDEN)
    except SiteError as err:
        raise BuilderError(str(err)) from None
    text = (text or "").strip()
    if not text:
        raise BuilderError(MSG_EMPTY)
    if len(text) > MAX_MESSAGE_CHARS:
        raise BuilderError(MSG_LONG)
    if _cap_reached(person_id):
        raise BuilderError(_limit_message())
    started = int(time.time())
    with _db() as db:
        # One transaction, so two requests cannot both pass the checks.
        db.execute("BEGIN IMMEDIATE")
        if _working(db, person_id):
            raise BuilderError(MSG_BUSY)
        working = db.execute(
            "SELECT COUNT(*) FROM builder_runs WHERE state='working' AND started_at>=?",
            (_stale_before(),),
        ).fetchone()[0]
        if working >= MAX_RUNNING:
            raise BuilderError(MSG_FULL)
        db.execute(
            "INSERT INTO builder_runs (person_id, state, started_at, message) "
            "VALUES (?, 'working', ?, '') ON CONFLICT(person_id) DO UPDATE SET "
            "state='working', started_at=excluded.started_at, message=''",
            (person_id, started),
        )
    thread = threading.Thread(
        target=_run, args=(person_id, display_name, text, started), daemon=True,
        name=f"builder-{person_id}",
    )
    try:
        thread.start()
    except BaseException:
        _set_run(person_id, "failed", MSG_BROKEN, started)
        raise


# ------------------------------------------------------------------- tools


class _Refused(Exception):
    """A tool refusal. The message goes back to the model."""


def _draft_dir(person_id: str) -> Path:
    draft = sites.safe_path(person_id, "draft", "x").parent
    try:
        if not stat.S_ISDIR(os.lstat(draft).st_mode):
            raise _Refused("The draft folder is not usable.")
    except FileNotFoundError:
        raise _Refused("The draft folder does not exist.") from None
    return draft


def _safe(person_id: str, area: str, rel: object) -> Path:
    if not isinstance(rel, str):
        raise _Refused("The path must be text.")
    try:
        return sites.safe_path(person_id, area, rel)
    except SiteError as err:
        raise _Refused(str(err)) from None


def _entry_mode(path: Path) -> int | None:
    try:
        return os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None


def _make_parents(base: Path, path: Path) -> None:
    """Create the folders between base and path. Refuse any part that is a link."""
    current = base
    for part in path.relative_to(base).parts[:-1]:
        current = current / part
        with contextlib.suppress(FileExistsError):
            os.mkdir(current, 0o755)
        mode = _entry_mode(current)
        if mode is None or not stat.S_ISDIR(mode):
            raise _Refused(f"{current.relative_to(base)} is not a folder.")


def _check_parents(base: Path, path: Path) -> None:
    current = base
    for part in path.relative_to(base).parts[:-1]:
        current = current / part
        mode = _entry_mode(current)
        if mode is None:
            return
        if not stat.S_ISDIR(mode):
            raise _Refused(f"{current.relative_to(base)} is not a folder.")


def _existing_file_size(path: Path, rel: str) -> int:
    """Size of the regular file at path, 0 when absent. Refuse links and folders."""
    mode = _entry_mode(path)
    if mode is None:
        return 0
    if stat.S_ISLNK(mode):
        raise _Refused(f"{rel} is a link. Links are not allowed in a site.")
    if not stat.S_ISREG(mode):
        raise _Refused(f"{rel} is a folder, not a file.")
    return os.lstat(path).st_size


def _storage_check(person_id: str, adding: int) -> None:
    if sites.usage_bytes(person_id) + adding > sites.storage_limit(person_id):
        mb = sites.storage_limit(person_id) // (1024 * 1024)
        raise _Refused(
            f"This would pass the person's storage limit of {mb} MB. "
            "Make the file smaller or delete files that are not needed. "
            "The person can delete photos on their page, or ask their host "
            "to raise the limit."
        )


def tool_list_files(person_id: str) -> str:
    with sites._lock:
        draft = _draft_dir(person_id)
        lines = []
        for root, dirs, files in os.walk(draft, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs
                if (m := _entry_mode(Path(root) / d)) is not None and stat.S_ISDIR(m)
            )
            for name in sorted(files):
                full = Path(root) / name
                mode = _entry_mode(full)
                if mode is None or not stat.S_ISREG(mode):
                    continue
                rel = full.relative_to(draft).as_posix()
                lines.append(f"{rel} ({os.lstat(full).st_size} bytes)")
    return "\n".join(lines) if lines else "The draft is empty."


def tool_read_file(person_id: str, path: object) -> str:
    with sites._lock:
        draft = _draft_dir(person_id)
        full = _safe(person_id, "draft", path)
        _check_parents(draft, full)
        mode = _entry_mode(full)
        if mode is None:
            raise _Refused(f"{path} does not exist.")
        if stat.S_ISLNK(mode):
            raise _Refused(f"{path} is a link and cannot be read.")
        if not stat.S_ISREG(mode):
            raise _Refused(f"{path} is a folder, not a file.")
        if full.suffix not in TEXT_TYPES:
            raise _Refused(f"{path} is not a text file.")
        fd = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(MAX_WRITE_BYTES + 1)
    if len(data) > MAX_WRITE_BYTES:
        raise _Refused(f"{path} is larger than 200 KB.")
    return data.decode("utf-8", errors="replace")


def tool_write_file(person_id: str, path: object, content: object) -> str:
    if not isinstance(content, str):
        raise _Refused("The content must be text.")
    if FORBIDDEN.search(content):
        raise _Refused(
            "Refused: the content has a <script> tag, an on...= event attribute "
            "or a javascript: link. Sites run no JavaScript. Write it without them."
        )
    data = content.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise _Refused("Refused: a file can be at most 200 KB.")
    with sites._lock:
        draft = _draft_dir(person_id)
        full = _safe(person_id, "draft", path)
        if full.suffix not in TEXT_TYPES:
            raise _Refused("Refused: write_file writes only .html, .css, .txt and .svg files.")
        _check_parents(draft, full)
        old = _existing_file_size(full, str(path))
        _storage_check(person_id, len(data) - old)
        _make_parents(draft, full)
        sites.replace_file(full, data)
    return f"Wrote {path} ({len(data)} bytes)."


def tool_delete_file(person_id: str, path: object) -> str:
    if path == "index.html":
        raise _Refused("index.html is the front page. Write a new one instead of deleting it.")
    with sites._lock:
        draft = _draft_dir(person_id)
        full = _safe(person_id, "draft", path)
        _check_parents(draft, full)
        mode = _entry_mode(full)
        if mode is None:
            raise _Refused(f"{path} does not exist.")
        if stat.S_ISLNK(mode):
            raise _Refused(f"{path} is a link. Ask the person to remove it.")
        if not stat.S_ISREG(mode):
            raise _Refused(f"{path} is a folder, not a file.")
        os.unlink(full)
    return f"Deleted {path}."


def tool_list_uploads(person_id: str) -> str:
    with sites._lock:
        items = uploads.list_uploads(person_id)
    if not items:
        return "The person has not uploaded any photos."
    lines = []
    for item in items:
        dims = (
            f", {item['width']} x {item['height']} pixels"
            if item["width"] and item["height"] else ""
        )
        lines.append(f"{item['name']} ({item['bytes']} bytes{dims})")
    return "\n".join(lines)


def tool_copy_upload(person_id: str, name: object, path: object) -> str:
    """Put an upload into the draft as a hard link, so it uses no extra space.

    Uploads are written once and never changed, and the draft's writers
    replace files instead of changing them, so the shared copy never changes.
    """
    with sites._lock:
        draft = _draft_dir(person_id)
        src = _safe(person_id, "uploads", name)
        dst = _safe(person_id, "draft", path)
        if src.suffix != dst.suffix or dst.suffix not in SERVED_TYPES:
            raise _Refused("Refused: keep the photo's file extension in the new path.")
        if src.parent != sites.safe_path(person_id, "uploads", "x").parent:
            raise _Refused(f"There is no upload named {name}.")
        try:
            fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            raise _Refused(f"There is no upload named {name}.") from None
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise _Refused(f"There is no upload named {name}.")
        _check_parents(draft, dst)
        _existing_file_size(dst, str(path))  # refuses a link or a folder
        _make_parents(draft, dst)
        tmp = dst.with_name(f".tmp-{secrets.token_hex(6)}")
        os.link(src, tmp, follow_symlinks=False)
        try:
            # The new name must be the same file that was checked above.
            linked = os.lstat(tmp)
            if not stat.S_ISREG(linked.st_mode) or (linked.st_dev, linked.st_ino) != (
                st.st_dev, st.st_ino
            ):
                raise _Refused(f"There is no upload named {name}.")
            os.replace(tmp, dst)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    return f"Copied {name} to {path}."


def _call_tool(person_id: str, name: str, raw_args: object) -> str:
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else {}
    except json.JSONDecodeError:
        return "Refused: the tool arguments were not valid JSON."
    if not isinstance(args, dict):
        return "Refused: the tool arguments must be an object."
    try:
        if name == "list_files":
            return tool_list_files(person_id)
        if name == "read_file":
            return tool_read_file(person_id, args.get("path"))
        if name == "write_file":
            return tool_write_file(person_id, args.get("path"), args.get("content"))
        if name == "delete_file":
            return tool_delete_file(person_id, args.get("path"))
        if name == "list_uploads":
            return tool_list_uploads(person_id)
        if name == "copy_upload":
            return tool_copy_upload(person_id, args.get("name"), args.get("path"))
        return f"Refused: there is no tool named {name}."
    except _Refused as err:
        msg = str(err)
        return msg if msg.startswith("Refused") else f"Refused: {msg}"
    except SiteError as err:
        return f"Refused: {err}"
    except OSError as err:
        log.warning("Builder tool %s failed: %s", name, type(err).__name__)
        return "Refused: the file could not be changed."


# -------------------------------------------------------------------- run


def _host_name() -> str:
    return auth.get_store().get("host_name") or HOST_FALLBACK


def _credit_stop() -> _Stop:
    return _Stop("failed", f"The assistant is out of credit. Ask {_host_name()}.")


def _other_stop() -> _Stop:
    return _Stop("failed", f"The assistant could not answer. Ask {_host_name()}.")


def _is_credit(status: int, body: object) -> bool:
    """402, or another 4xx (not 429) whose body mentions credit."""
    if status == 402:
        return True
    return 400 <= status < 500 and status != 429 and _about_credit(body)


def _about_credit(body: object) -> bool:
    """True when an error body says the account is out of credit. Read, never shown."""
    try:
        text = json.dumps(body) if not isinstance(body, str) else body
    except (TypeError, ValueError):
        return False
    return "credit" in text.lower()


def _request(person_id: str, key: str, model: str, messages: list[dict]) -> httpx.Response:
    try:
        return httpx.post(
            f"{API_BASE}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "messages": messages,
                "tools": TOOLS,
                "max_tokens": MAX_TOKENS,
                "usage": {"include": True},
            },
            timeout=REQUEST_TIMEOUT,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        # Never sent, so never billed.
        raise _Stop("failed", MSG_NO_ANSWER) from None
    except httpx.HTTPError:
        # Sent, and maybe billed: a read or write timeout, or a dropped answer.
        _charge_estimate(person_id, model, messages)
        raise _Stop("failed", MSG_NO_ANSWER) from None


def _context_message(person_id: str, display_name: str) -> str:
    return (
        f"The person you are helping is {display_name.strip() or 'a member of this family'}.\n\n"
        f"Files in the draft:\n{tool_list_files(person_id)}\n\n"
        f"Uploaded photos:\n{tool_list_uploads(person_id)}"
    )


def _run(person_id: str, display_name: str, text: str, started: int) -> None:
    state, message = "failed", MSG_BROKEN
    reply: str | None = None
    try:
        reply = _converse(person_id, display_name, text)
        state, message = "done", reply
    except _Stop as stop:
        state, message = stop.state, stop.message
    except _Refused as err:
        state, message = "failed", str(err)
    except Exception as err:  # noqa: BLE001 - the run must always end
        log.warning("Builder run failed: %s", type(err).__name__)
    finally:
        try:
            # A person deleted during the run leaves no conversation behind.
            if sites.get(person_id) is not None:
                _save_message(person_id, "user", text)
                if reply is not None:
                    _save_message(person_id, "assistant", reply)
        finally:
            _set_run(person_id, state, message, started)


def _check_allowed(person_id: str) -> tuple[str, str]:
    """Return (key, model), or stop the run when the host turned the builder
    off, or the person's site is gone or stopped."""
    store = auth.get_store()
    key = store.get(KEY_SETTING)
    model = store.get(MODEL_SETTING)
    if not key or not model:
        raise _Stop("failed", MSG_OFF)
    try:
        site = sites.get(person_id)
    except SiteError:
        site = None
    if site is None:
        raise _Stop("failed", MSG_NO_SITE)
    if not site.allowed:
        raise _Stop("failed", sites.MSG_FORBIDDEN)
    return key, model


def _converse(person_id: str, display_name: str, text: str) -> str:
    _check_allowed(person_id)
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _context_message(person_id, display_name)},
    ]
    for role, content in history(person_id, HISTORY_MESSAGES):
        messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": text})

    calls = 0
    while True:
        # Checked before every request, so turning the builder off or
        # stopping the person ends the run at once.
        key, model = _check_allowed(person_id)
        if _cap_reached(person_id):
            raise _Stop("failed", _limit_message())
        resp = _request(person_id, key, model, messages)
        status = resp.status_code
        if status != 200:
            log.warning("OpenRouter answered %s", status)
            body: object = None
            with contextlib.suppress(Exception):
                body = resp.json()
            if _is_credit(status, body):
                raise _credit_stop()
            if status >= 500 or status in (408, 429):
                raise _Stop("failed", MSG_NO_ANSWER)
            raise _other_stop()
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            log.warning("OpenRouter answered 200 with a body that does not parse")
            _charge_estimate(person_id, model, messages)
            raise _Stop("failed", MSG_NO_ANSWER)
        error = data.get("error")
        if error:
            _charge_estimate(person_id, model, messages)
            code = error.get("code") if isinstance(error, dict) else None
            if not isinstance(code, int) or isinstance(code, bool):
                code = None
            if code is None:
                log.warning("OpenRouter answered 200 with an error")
            else:
                log.warning("OpenRouter answered 200 with an error, code %d", code)
            if _is_credit(code or 400, error):
                raise _credit_stop()
            if isinstance(code, int) and (code >= 500 or code in (408, 429)):
                raise _Stop("failed", MSG_NO_ANSWER)
            raise _other_stop()
        _record_spend(person_id, model, data.get("usage"))
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise _Stop("failed", MSG_NO_ANSWER)
        msg = choices[0].get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        content = msg.get("content") if isinstance(msg.get("content"), str) else ""
        if not tool_calls:
            return content.strip() or "Done."
        messages.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})
        for call in tool_calls:
            if calls >= MAX_TOOL_CALLS:
                return MSG_TOO_MANY
            calls += 1
            fn = call.get("function") if isinstance(call, dict) else None
            fn = fn if isinstance(fn, dict) else {}
            result = _call_tool(person_id, str(fn.get("name", "")), fn.get("arguments"))
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", "") if isinstance(call, dict) else "",
                "content": result,
            })
        if calls >= MAX_TOOL_CALLS:
            return MSG_TOO_MANY
