"""FastAPI app, routes and sessions."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import ipaddress

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import apple_profile, arrival, auth, builder, dns_check, notices, sender, sites, sso, uploads
from .config import (
    MOC_HOSTNAME,
    MOC_POSTMASTER_SECRET,
    MOC_SECRET_KEY,
    MOC_WEBMAIL_HOSTNAME,
    STALWART_ADMIN_SECRET,
    STALWART_ADMIN_USER,
    STALWART_URL,
)
from .sender import SMTP2GO, PartlyApplied, SenderError
from .stalwart import (
    ADDRESS_RE,
    ReloadPending,
    Stalwart,
    StalwartError,
    WrongPassword,
    calendar_shares,
    is_hidden,
    share_calendar,
    unshare_calendar,
)

HERE = Path(__file__).parent
MAX_UPLOAD_REQUEST = 60 * 1024 * 1024

if not MOC_SECRET_KEY:
    raise RuntimeError("MOC_SECRET_KEY is not set")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Run the delivery failure checker while the front is up."""
    try:
        sites.rebuild_links()
    except Exception as err:  # noqa: BLE001 - the front starts anyway
        logging.getLogger(__name__).warning(
            "Website links not rebuilt: %s", type(err).__name__
        )
    try:
        # Sites whose person lost the domain while the front was older.
        owners = {s.person_id for s in sites.all_sites()}
        if owners:
            for person in get_stalwart().people():
                if person.id in owners:
                    sites.sync_domain(person.id, person_domains(person))
    except Exception as err:  # noqa: BLE001 - checked again on each page view
        logging.getLogger(__name__).warning(
            "Website domains not checked: %s", type(err).__name__
        )
    builder.mark_interrupted()
    task = asyncio.create_task(notices.run_forever())
    cleanup = asyncio.create_task(sso.discard_expired())
    try:
        yield
    finally:
        task.cancel()
        cleanup.cancel()
        await asyncio.gather(task, cleanup, return_exceptions=True)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
# No cookie domain: the session cookie stays on the mail hostname and is never
# sent to the webmail hostname.
app.add_middleware(
    SessionMiddleware,
    secret_key=MOC_SECRET_KEY,
    https_only=True,
    same_site="lax",
    max_age=12 * 60 * 60,
)


@app.middleware("http")
async def limit_site_uploads(request: Request, call_next):
    """Refuse a website upload over 60 MB before the body is read."""
    if request.url.path.startswith("/me/site/"):
        try:
            size = int(request.headers.get("content-length", "0"))
        except ValueError:
            size = 0
        if size > MAX_UPLOAD_REQUEST:
            return PlainTextResponse("That upload is larger than 60 MB.", status_code=413)
    return await call_next(request)


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if exc.status_code == 303:
        return RedirectResponse(exc.headers["Location"], status_code=303)
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


def page(request: Request, name: str, status: int = 200, **context) -> HTMLResponse:
    context["token"] = auth.form_token(request)
    context["flash"] = request.session.pop("flash", [])
    return templates.TemplateResponse(request, name, context, status_code=status)


@app.get("/")
def home():
    return RedirectResponse("/setup", status_code=303)


@app.get("/setup", response_class=HTMLResponse)
def setup(request: Request):
    if auth.is_host(request):
        try:
            blocked, blocked_error = blocked_rows(get_stalwart()), ""
        except StalwartError:
            blocked, blocked_error = [], "Could not read blocked addresses from the mail server."
        return page(
            request,
            "setup.html",
            blocked=blocked,
            blocked_error=blocked_error,
            reload_pending=request.session.get(RELOAD_PENDING_KEY) is True,
            reload_message=MSG_UNBLOCK_PENDING,
        )
    if auth.host_password_exists():
        return page(request, "host_login.html")
    if not auth.setup_code_exists():
        return page(request, "setup_unavailable.html", status=503)
    return page(request, "setup_code.html")


@app.post("/setup/claim", response_class=HTMLResponse)
def claim(
    request: Request,
    code: str = Form(""),
    password: str = Form(""),
    password2: str = Form(""),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    if auth.host_password_exists():
        return RedirectResponse("/setup", status_code=303)
    client = auth.client_address(request)
    attempt = auth.reserve_attempt(client)
    if attempt is None:
        return page(request, "setup_code.html", status=429, error=auth.MSG_RATE_LIMITED)
    if not auth.check_setup_code(code):
        return page(request, "setup_code.html", status=403, error=auth.MSG_WRONG_CODE)
    auth.release_attempt(attempt)
    if password != password2:
        return page(request, "setup_code.html", status=400, error=auth.MSG_MISMATCH)
    if len(password) < auth.MIN_PASSWORD:
        return page(request, "setup_code.html", status=400, error=auth.MSG_SHORT)
    if not auth.get_store().claim_host(auth.hash_password(password), auth.SETUP_CODE_KEY):
        return RedirectResponse("/setup", status_code=303)
    # A person signed in to their own page in this browser stays signed in.
    auth.start_host_session(request)
    return RedirectResponse("/setup", status_code=303)


@app.post("/setup/login", response_class=HTMLResponse)
def login(request: Request, password: str = Form(""), token: str = Form("")):
    auth.check_form_token(request, token)
    client = auth.client_address(request)
    attempt = auth.reserve_attempt(client)
    if attempt is None:
        return page(request, "host_login.html", status=429, error=auth.MSG_RATE_LIMITED)
    if not auth.check_host_password(password):
        return page(request, "host_login.html", status=403, error=auth.MSG_WRONG_PASSWORD)
    auth.release_attempt(attempt)
    # A person signed in to their own page in this browser stays signed in.
    auth.start_host_session(request)
    return RedirectResponse("/setup", status_code=303)


@app.post("/setup/signout")
def signout(request: Request, token: str = Form("")):
    auth.check_form_token(request, token)
    request.session.pop("host", None)
    request.session.pop("csrf", None)
    return RedirectResponse("/setup", status_code=303)


# ---- sending (SMTP2GO) -------------------------------------------------------

API_KEY_SETTING = "smtp2go_api_key"
PLAN_SETTING = "sending_daily_plan"
DEFAULT_PLAN = 200
MSG_STALWART = "The mail server did not accept this change. Try again."


def get_stalwart() -> Stalwart:
    return Stalwart(STALWART_URL, STALWART_ADMIN_USER, STALWART_ADMIN_SECRET)


def daily_plan() -> int:
    value = auth.get_store().get(PLAN_SETTING)
    return int(value) if value and value.isdigit() and int(value) > 0 else DEFAULT_PLAN


def sending_page(request: Request, status: int = 200, notices=(), errors=(), replace=False):
    """Render the sending section. Reads SMTP2GO only when a key is saved."""
    errors = list(errors)
    key = auth.get_store().get(API_KEY_SETTING)
    sent = None
    missing: list[str] = []
    if key and not replace:
        client = SMTP2GO(key)
        try:
            missing = client.missing_permissions()
            user = get_stalwart().relay_user(sender.ROUTE_NAME)
            if user and "/email/search" not in missing:
                sent = client.sent_today(user)
        except SenderError as exc:
            errors.append(str(exc))
        except StalwartError:
            errors.append(MSG_STALWART)
    return page(
        request,
        "sending.html",
        status=status,
        configured=bool(key),
        replace=replace,
        sent=sent,
        missing=missing,
        plan=daily_plan(),
        notices=list(notices),
        errors=errors,
    )


@app.get("/setup/sending", response_class=HTMLResponse)
def sending(request: Request, replace: str = ""):
    auth.require_host(request)
    return sending_page(request, replace=bool(replace))


@app.post("/setup/sending", response_class=HTMLResponse)
def sending_save(
    request: Request,
    smtp_user: str = Form(""),
    smtp_password: str = Form(""),
    api_key: str = Form(""),
    token: str = Form(""),
):
    auth.require_host(request)
    auth.check_form_token(request, token)
    smtp_user, api_key = smtp_user.strip(), api_key.strip()
    if not (smtp_user and smtp_password and api_key):
        return sending_page(
            request, 400, errors=["Fill in all three fields."], replace=True
        )

    def refuse(message: str):
        return sending_page(request, 400, errors=[message], replace=True)

    # Check both sets of values before anything is changed.
    try:
        sender.check_login(smtp_user, smtp_password)
        SMTP2GO(api_key).missing_permissions()
    except SenderError as exc:
        return refuse(str(exc))
    try:
        sender.configure_relay(get_stalwart(), smtp_user, smtp_password)
    except PartlyApplied as exc:
        return refuse(str(exc))
    except StalwartError:
        return refuse(MSG_STALWART)
    auth.get_store().set(API_KEY_SETTING, api_key)
    return sending_page(request)


@app.post("/setup/sending/plan", response_class=HTMLResponse)
def sending_plan(request: Request, plan: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    if not plan.isdigit() or not 0 < int(plan) <= 1_000_000:
        return sending_page(request, 400, errors=["Enter a whole number above 0."])
    auth.get_store().set(PLAN_SETTING, plan)
    return sending_page(request, notices=["Emails per day saved."])


# ---- domains -----------------------------------------------------------------

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
)
MSG_BAD_DOMAIN = (
    "Enter a domain name such as ourfamily.com, with letters, digits, hyphens and dots."
)
MSG_DOMAIN_EXISTS = "That domain is already added."
MSG_NO_SENDING = "Sending is not set up yet. Set up sending first, then press Retry."
MSG_NO_SENDER_DOMAIN = "Sending is not set up for this domain yet."
MSG_NOT_ARRIVED = (
    "Not arrived yet. Check that port 25 is open to the internet on this server and its provider."
)
MSG_MAILBOX = "Could not read the postmaster mailbox."
MSG_DEFAULT_DOMAIN = "The main domain cannot be removed."
ARRIVAL_PREFIX = "arrival_code_"
IMAP_HOST = "stalwart"
IMAP_PORT = 993


def clean_domain(raw: str) -> str | None:
    name = raw.strip().lower()
    return name if DOMAIN_RE.match(name) else None


def domain_or_404(name: str) -> str:
    cleaned = clean_domain(name)
    if not cleaned:
        raise HTTPException(status_code=404, detail="No such domain.")
    return cleaned


def postmaster_account(st: Stalwart, domains):
    """The postmaster person and the extra addresses it has, as (local, domain id)."""
    default = next((d for d in domains if d.is_default), None)
    if not default:
        raise StalwartError("notFound", "no main domain")
    person = st.find_by_address(f"postmaster@{default.name}")
    if not person:
        raise StalwartError("notFound", "no postmaster account")
    ids = {d.name.lower(): d.id for d in domains}
    extras = []
    for address in person.extra_addresses:
        local, _, dom = address.rpartition("@")
        if dom.lower() in ids:
            extras.append((local, ids[dom.lower()]))
    return default, person, extras


def ensure_postmaster_address(st: Stalwart, name: str) -> None:
    domains = st.domains()
    target = next((d for d in domains if d.name.lower() == name), None)
    if target is None:
        return  # the domain is gone, so it needs no postmaster address
    _, person, extras = postmaster_account(st, domains)
    if ("postmaster", target.id) not in extras:
        st.set_addresses(person.id, extras + [("postmaster", target.id)])


def finish_domain(st: Stalwart, name: str) -> list[str]:
    """Make sure postmaster@name exists and SMTP2GO knows the domain.

    Returns the problems to show. Every step is safe to run again.
    """
    problems: list[str] = []
    try:
        ensure_postmaster_address(st, name)
    except StalwartError:
        problems.append(
            "The domain was added, but its postmaster address was not. Press Retry."
        )
    key = auth.get_store().get(API_KEY_SETTING)
    if not key:
        problems.append(MSG_NO_SENDING)
        return problems
    client = SMTP2GO(key)
    try:
        try:
            client.domain_status(name)
        except SenderError as exc:
            if str(exc) != sender.MSG_NO_DOMAIN:
                raise
            client.add_domain(name)
    except SenderError as exc:
        problems.append(f"{MSG_NO_SENDER_DOMAIN} {exc}")
    return problems


def utc_text(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def arrival_state(name: str, default_domain: str):
    """The arrival test for a domain: None when not started."""
    saved = arrival.unpack(auth.get_store().get(ARRIVAL_PREFIX + name))
    if not saved:
        return None
    code, made = saved
    state = {"code": code, "made": utc_text(made), "arrived": None, "folder": "", "error": ""}
    if not MOC_POSTMASTER_SECRET:
        state["error"] = MSG_MAILBOX
        return state
    try:
        found = arrival.find(
            IMAP_HOST,
            IMAP_PORT,
            MOC_HOSTNAME,
            f"postmaster@{default_domain}",
            MOC_POSTMASTER_SECRET,
            code,
            made,
        )
    except arrival.ArrivalError as exc:
        state["error"] = str(exc)
        return state
    if found:
        state["arrived"] = utc_text(found.at)
        state["folder"] = found.folder
    return state


def domain_page(
    request: Request, name: str, status: int = 200, notices=(), errors=(), verify=False
):
    st = get_stalwart()
    try:
        domains = st.domains()
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    domain = next((d for d in domains if d.name.lower() == name), None)
    if not domain:
        raise HTTPException(status_code=404, detail="No such domain.")
    default = next((d for d in domains if d.is_default), None)
    errors = list(errors)
    postmaster_missing = False
    if not domain.is_default:
        # The main domain's postmaster is the account's own address. Other
        # domains need it as an extra address.
        try:
            _, _, extras = postmaster_account(st, domains)
            postmaster_missing = ("postmaster", domain.id) not in extras
        except StalwartError:
            postmaster_missing = True
    sender_status = None
    key = auth.get_store().get(API_KEY_SETTING)
    if not key:
        errors.append(MSG_NO_SENDING)
    else:
        client = SMTP2GO(key)
        try:
            sender_status = (
                client.verify_domain(name) if verify else client.domain_status(name)
            )
        except SenderError as exc:
            errors.append(
                MSG_NO_SENDER_DOMAIN if str(exc) == sender.MSG_NO_DOMAIN else str(exc)
            )
    expected = dns_check.records_for(
        name, MOC_HOSTNAME, sender_status.records if sender_status else []
    )
    checked = dns_check.check(expected)
    ready = dns_check.domain_ready(checked, sender_status)
    checked.append(dns_check.wildcard_row(name, MOC_HOSTNAME))
    bare = bare_choice(st, name)
    ipv6 = dns_check.with_ipv6([MOC_HOSTNAME, MOC_WEBMAIL_HOSTNAME])
    # The arrival test needs only the MX record, so it is offered before sending
    # is set up too.
    mx_found = any(c.expected.type == "MX" and c.found for c in checked)
    test = arrival_state(name, default.name) if mx_found and default else None
    return page(
        request,
        "domain.html",
        status=status,
        domain_name=name,
        is_default=domain.is_default,
        rows=checked,
        sender_ok=sender_status is not None,
        sender_verified=bool(sender_status and sender_status.verified),
        ready=ready,
        mx_found=mx_found,
        postmaster_missing=postmaster_missing,
        ipv6=ipv6,
        test=test,
        bare=bare,
        notices=list(notices),
        errors=errors,
    )


def bare_choice(st: Stalwart, name: str) -> dict:
    """The bare domain choice on the domain page.

    Offered only when the domain itself points at this server. The choice
    holds the people whose site is on this domain and allowed.
    """
    current = sites.bare_owner(name)
    offered = name not in (MOC_HOSTNAME, MOC_WEBMAIL_HOSTNAME) and \
        dns_check.points_at_server(name, MOC_HOSTNAME)
    choice = {"offered": offered, "current": current, "current_name": "", "people": []}
    if not (offered or current):
        return choice
    try:
        names = {p.id: p.name or p.address for p in st.people()}
    except StalwartError:
        names = {}
    for site in sites.all_sites():
        if site.domain == name and site.allowed:
            choice["people"].append(
                {"id": site.person_id, "label": f"{names.get(site.person_id, site.person_id)} ({site.name}.{site.domain})"}
            )
    if current:
        choice["current_name"] = names.get(current, current)
    return choice


def domains_page(request: Request, status: int = 200, errors=(), value=""):
    try:
        domains = get_stalwart().domains()
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    return page(
        request,
        "domains.html",
        status=status,
        domains=sorted(domains, key=lambda d: (not d.is_default, d.name)),
        errors=list(errors),
        value=value,
    )


@app.get("/setup/domains", response_class=HTMLResponse)
def domains_list(request: Request):
    auth.require_host(request)
    return domains_page(request)


@app.post("/setup/domains", response_class=HTMLResponse)
def domain_add(request: Request, domain: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    name = clean_domain(domain)
    if not name:
        return domains_page(request, 400, errors=[MSG_BAD_DOMAIN], value=domain)
    st = get_stalwart()
    try:
        if st.domain_by_name(name):
            return domains_page(request, 400, errors=[MSG_DOMAIN_EXISTS], value=domain)
        st.create_domain(name)
    except StalwartError:
        return domains_page(request, 502, errors=[MSG_STALWART], value=domain)
    # The domain page itself shows the "sending not set up" line.
    problems = [m for m in finish_domain(st, name) if m != MSG_NO_SENDING]
    request.session["flash"] = ["Domain added."] + problems
    return RedirectResponse(f"/setup/domains/{name}", status_code=303)


@app.get("/setup/domains/{name}", response_class=HTMLResponse)
def domain_show(request: Request, name: str):
    auth.require_host(request)
    return domain_page(request, domain_or_404(name))


@app.post("/setup/domains/{name}/check", response_class=HTMLResponse)
def domain_check(request: Request, name: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    return domain_page(request, domain_or_404(name), verify=True)


@app.post("/setup/domains/{name}/retry", response_class=HTMLResponse)
def domain_retry(request: Request, name: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    name = domain_or_404(name)
    st = get_stalwart()
    try:
        if not st.domain_by_name(name):
            raise HTTPException(status_code=404, detail="No such domain.")
        problems = [m for m in finish_domain(st, name) if m != MSG_NO_SENDING]
    except StalwartError:
        return domain_page(request, name, 502, errors=[MSG_STALWART])
    request.session["flash"] = problems or ["Done."]
    return RedirectResponse(f"/setup/domains/{name}", status_code=303)


@app.post("/setup/domains/{name}/test", response_class=HTMLResponse)
def domain_test(request: Request, name: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    name = domain_or_404(name)
    try:
        if not get_stalwart().domain_by_name(name):
            raise HTTPException(status_code=404, detail="No such domain.")
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    auth.get_store().set(
        ARRIVAL_PREFIX + name, arrival.pack(arrival.new_code(), int(time.time()))
    )
    return RedirectResponse(f"/setup/domains/{name}", status_code=303)


@app.post("/setup/domains/{name}/remove", response_class=HTMLResponse)
def domain_remove(request: Request, name: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    name = domain_or_404(name)
    st = get_stalwart()
    try:
        domains = st.domains()
        domain = next((d for d in domains if d.name.lower() == name), None)
        if not domain:
            raise HTTPException(status_code=404, detail="No such domain.")
        if domain.is_default:
            return domain_page(request, name, 400, errors=[MSG_DEFAULT_DOMAIN])
        using = sorted(
            a
            for p in st.people()
            for a in [p.address, *p.extra_addresses]
            if a.lower().endswith("@" + name) and a.lower() != f"postmaster@{name}"
        )
        if using:
            return domain_page(
                request,
                name,
                400,
                errors=[
                    "These addresses still use this domain: "
                    + ", ".join(using)
                    + ". Remove them first."
                ],
            )
        _, person, extras = postmaster_account(st, domains)
        st.set_addresses(person.id, [e for e in extras if e != ("postmaster", domain.id)])
        try:
            st.destroy_domain(domain.id)
        except StalwartError:
            # Put the postmaster address back so the domain is as it was.
            try:
                ensure_postmaster_address(st, name)
            except StalwartError:
                pass
            raise
    except StalwartError:
        return domain_page(request, name, 502, errors=[MSG_STALWART])
    auth.get_store().delete(ARRIVAL_PREFIX + name)
    sites.set_bare_domain(name, None)
    notes = ["Domain removed."]
    key = auth.get_store().get(API_KEY_SETTING)
    if key:
        try:
            SMTP2GO(key).remove_domain(name)
        except SenderError as exc:
            if str(exc) != sender.MSG_NO_DOMAIN:
                notes.append(
                    f"SMTP2GO still lists {name} ({exc}). Remove it in SMTP2GO."
                )
    request.session["flash"] = notes
    return RedirectResponse("/setup/domains", status_code=303)


@app.post("/setup/domains/{name}/bare", response_class=HTMLResponse)
def domain_bare(request: Request, name: str, person_id: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    name = domain_or_404(name)
    st = get_stalwart()
    try:
        if not st.domain_by_name(name):
            raise HTTPException(status_code=404, detail="No such domain.")
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    person_id = person_id.strip()
    try:
        if not person_id:
            sites.set_bare_domain(name, None)
            request.session["flash"] = [f"{name} shows no website."]
            return RedirectResponse(f"/setup/domains/{name}", status_code=303)
        if name in (MOC_HOSTNAME, MOC_WEBMAIL_HOSTNAME):
            raise sites.SiteError("This domain is the server's own name.")
        site = sites.get(person_id) if ID_RE.match(person_id) else None
        if site is None or site.domain != name or not site.allowed:
            raise sites.SiteError(f"Choose a person whose website is on {name}.")
        if not dns_check.points_at_server(name, MOC_HOSTNAME):
            raise sites.SiteError(f"{name} does not point at this server yet.")
        sites.set_bare_domain(name, person_id)
    except sites.SiteError as exc:
        return domain_page(request, name, 400, errors=[str(exc)])
    request.session["flash"] = [f"{name} now shows {site.name}.{site.domain}."]
    return RedirectResponse(f"/setup/domains/{name}", status_code=303)


# ---- people ------------------------------------------------------------------

DEFAULT_DAILY_LIMIT = 50
MAX_DAILY_LIMIT = 100_000
RESERVED_LOCALS = {"postmaster", "admin", "abuse"}
LOCAL_RE = re.compile(r"^[a-z0-9._+-]{1,64}$")
ID_RE = re.compile(r"^[a-z0-9]{1,32}$")
MSG_BAD_LOCAL = (
    "Use only lowercase letters, digits, dots, hyphens, underscores and plus signs"
    " before the @, up to 64 characters, not starting or ending with a dot."
)
MSG_NO_NAME = "Enter a name."
MSG_LIMIT = f"Enter a whole number from 1 to {MAX_DAILY_LIMIT}."
MSG_LIMIT_SAVE = "The mail server did not accept the limit. Try again."
MSG_REMOVED = "Removed. The nightly copies still hold this mailbox until they rotate out after 7 days."


class AddressProblem(Exception):
    """An address the host typed cannot be used. The message is plain text."""


def invite_link(token: str) -> str:
    return f"https://{MOC_HOSTNAME}/invite/{token}"


def parse_address(raw: str, domain_ids: dict[str, str]) -> tuple[str, str, str]:
    """Check one address. Returns (address, local part, domain id)."""
    address = raw.strip().lower()
    local, at, dom = address.rpartition("@")
    if not at or not local:
        raise AddressProblem(f"{raw.strip()} is not an email address.")
    if not LOCAL_RE.match(local) or local.startswith(".") or local.endswith("."):
        raise AddressProblem(f"{address}: {MSG_BAD_LOCAL}")
    if dom not in domain_ids:
        raise AddressProblem(f"{dom} is not one of your domains.")
    if local in RESERVED_LOCALS:
        raise AddressProblem(f"{address} is kept for the mail server. Choose another address.")
    return address, local, domain_ids[dom]


def check_addresses(
    st: Stalwart, main: str | None, extras_raw: str, keep_for: str | None = None
):
    """Check a main address (if given) and the extra addresses.

    Refuses an address that already belongs to anyone, other than the person
    `keep_for` (their own current addresses may stay). Returns
    (main as (address, local, domain id) or None, extras as a list of the same).
    """
    domain_ids = {d.name.lower(): d.id for d in st.domains()}
    taken = {}
    for p in st.people():
        if p.id == keep_for:
            continue
        for a in [p.address, *p.extra_addresses]:
            taken[a.lower()] = p
    wanted = []
    first = parse_address(main, domain_ids) if main is not None else None
    if first:
        wanted.append(first)
    extras = []
    for raw in re.split(r"[\s,;]+", extras_raw):
        if raw:
            extras.append(parse_address(raw, domain_ids))
    seen = set()
    for item in wanted + extras:
        if item[0] in seen:
            raise AddressProblem(f"{item[0]} is listed twice.")
        seen.add(item[0])
        if item[0] in taken:
            raise AddressProblem(f"{item[0]} already belongs to someone.")
    if keep_for:
        # The person's own main address cannot also be an extra address.
        own = st.person(keep_for).address.lower()
        if own in seen:
            raise AddressProblem(f"{own} is already this person's main address.")
    return first, extras


def person_state(person) -> str:
    if person.has_password:
        return "active"
    if auth.get_store().pending_invite(person.id):
        return "link not used"
    return "disabled"


def read_limits(st: Stalwart) -> tuple[int, dict[str, int], bool]:
    """The default daily limit, each person's own limit, and whether the
    default is stored in the mail server yet."""
    default, overrides = st.daily_limits()
    return (default or DEFAULT_DAILY_LIMIT), overrides, default is not None


def write_limits(st: Stalwart, default: int, overrides: dict[str, int]) -> str | None:
    """Store the limits. Returns a message for the host when it fails."""
    try:
        st.set_send_limits(default, overrides)
    except (ValueError, StalwartError):
        return MSG_LIMIT_SAVE
    return None


def parse_limit(raw: str) -> int | None:
    raw = raw.strip()
    if not (raw.isascii() and raw.isdigit()) or not 0 < int(raw) <= MAX_DAILY_LIMIT:
        return None
    return int(raw)


def people_page(request: Request, status: int = 200, errors=(), form=None):
    st = get_stalwart()
    try:
        everyone = st.people()
        domains = st.domains()
        default, overrides, _ = read_limits(st)
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    rows = []
    for p in sorted(everyone, key=lambda p: p.address):
        if is_hidden(p):
            continue
        rows.append(
            {
                "person": p,
                "state": person_state(p),
                "limit": overrides.get(p.address.lower()),
            }
        )
    return page(
        request,
        "people.html",
        status=status,
        rows=rows,
        domains=sorted(domains, key=lambda d: (not d.is_default, d.name)),
        default_limit=default,
        errors=list(errors),
        form=form or {},
    )


def person_or_404(st: Stalwart, person_id: str):
    if not ID_RE.match(person_id):
        raise HTTPException(status_code=404, detail="No such person.")
    try:
        person = st.person(person_id)
    except StalwartError as exc:
        if exc.type == "notFound":
            raise HTTPException(status_code=404, detail="No such person.")
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    if is_hidden(person):
        raise HTTPException(status_code=404, detail="No such person.")
    return person


def person_page(
    request: Request,
    person_id: str,
    status: int = 200,
    notices=(),
    errors=(),
    link: str | None = None,
    extras_value: str | None = None,
):
    st = get_stalwart()
    person = person_or_404(st, person_id)
    try:
        default, overrides, _ = read_limits(st)
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_STALWART)
    return page(
        request,
        "person_admin.html",
        status=status,
        person=person,
        state=person_state(person),
        own_limit=overrides.get(person.address.lower()),
        default_limit=default,
        link=link,
        extras_value=(
            extras_value
            if extras_value is not None
            else "\n".join(person.extra_addresses)
        ),
        notices=list(notices),
        errors=list(errors),
        **person_site_context(person),
    )


def site_state_text(site) -> str:
    if not site.allowed:
        return "turned off"
    if site.offline_by_host:
        return "offline, by you"
    if site.lost_domain:
        return "offline, no address on its domain"
    if site.offline:
        return "offline"
    if site.live_version is None:
        return "draft"
    return "live"


def person_site_context(person) -> dict:
    """The Website block on the host's page for one person."""
    site = sites.get(person.id)
    own_cap = builder.own_cap_cents(person.id)
    own_mb = sites.own_storage_mb(person.id) if site else None
    context = {
        "site": site,
        "site_host": f"{site.name}.{site.domain}" if site else "",
        "site_state": site_state_text(site) if site else "",
        "site_allowed": sites.is_allowed(person.id),
        "builder_on": builder.is_on(),
        "spent": dollars(builder.spent_microdollars(person.id) / 1_000_000),
        "cap": dollars(builder.cap_cents(person.id) / 100),
        "default_cap": dollars(builder.default_cap_cents() / 100),
        "own_cap": dollars(own_cap / 100) if own_cap is not None else "",
        "default_mb": sites.DEFAULT_STORAGE_MB,
        "own_mb": own_mb if own_mb is not None else "",
        "usage_mb": round(sites.usage_bytes(person.id) / (1024 * 1024), 1) if site else 0,
    }
    return context


@app.get("/setup/people", response_class=HTMLResponse)
def people_list(request: Request):
    auth.require_host(request)
    return people_page(request)


@app.post("/setup/people", response_class=HTMLResponse)
def person_add(
    request: Request,
    name: str = Form(""),
    local: str = Form(""),
    domain: str = Form(""),
    extras: str = Form(""),
    token: str = Form(""),
):
    auth.require_host(request)
    auth.check_form_token(request, token)
    form = {"name": name, "local": local, "domain": domain, "extras": extras}
    name = " ".join(name.split())
    if not name or len(name) > 100:
        return people_page(request, 400, errors=[MSG_NO_NAME], form=form)
    st = get_stalwart()
    try:
        main, extra = check_addresses(
            st, f"{local.strip()}@{domain.strip()}", extras
        )
    except AddressProblem as exc:
        return people_page(request, 400, errors=[str(exc)], form=form)
    except StalwartError:
        return people_page(request, 502, errors=[MSG_STALWART], form=form)
    _, main_local, main_domain_id = main
    try:
        person_id = st.create_person(main_local, main_domain_id, name)
    except StalwartError:
        return people_page(request, 502, errors=[MSG_STALWART], form=form)
    if extra:
        try:
            st.set_addresses(person_id, [(l, d) for _, l, d in extra])
        except StalwartError:
            try:
                st.destroy_person(person_id)
            except StalwartError:
                pass
            return people_page(request, 502, errors=[MSG_STALWART], form=form)
    notices = ["Person added."]
    try:
        default, overrides, stored = read_limits(st)
        if not stored:
            problem = write_limits(st, default, overrides)
            if problem:
                notices.append(problem)
    except StalwartError:
        notices.append(MSG_LIMIT_SAVE)
    token_value = auth.get_store().add_invite(person_id)
    return person_page(
        request, person_id, notices=notices, link=invite_link(token_value)
    )


@app.post("/setup/people/limit", response_class=HTMLResponse)
def people_default_limit(request: Request, limit: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    value = parse_limit(limit)
    if value is None:
        return people_page(request, 400, errors=[MSG_LIMIT])
    st = get_stalwart()
    try:
        _, overrides, _ = read_limits(st)
    except StalwartError:
        return people_page(request, 502, errors=[MSG_STALWART])
    problem = write_limits(st, value, overrides)
    if problem:
        return people_page(request, 502, errors=[problem])
    request.session["flash"] = ["Daily limit saved."]
    return RedirectResponse("/setup/people", status_code=303)


@app.get("/setup/people/{person_id}", response_class=HTMLResponse)
def person_show(request: Request, person_id: str):
    auth.require_host(request)
    return person_page(request, person_id)


def new_link(request: Request, person_id: str, notice: str):
    person = person_or_404(get_stalwart(), person_id)
    store = auth.get_store()
    store.drop_invites(person.id)
    token_value = store.add_invite(person.id)
    return person_page(request, person.id, notices=[notice], link=invite_link(token_value))


@app.post("/setup/people/{person_id}/link", response_class=HTMLResponse)
def person_link(request: Request, person_id: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    return new_link(request, person_id, "New link made. Older links no longer work.")


@app.post("/setup/people/{person_id}/enable", response_class=HTMLResponse)
def person_enable(request: Request, person_id: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    return new_link(
        request, person_id, "Enabled. They sign in again after choosing a password with this link."
    )


@app.post("/setup/people/{person_id}/disable", response_class=HTMLResponse)
def person_disable(request: Request, person_id: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = person_or_404(st, person_id)
    auth.get_store().drop_invites(person.id)
    try:
        st.clear_password(person.id)
    except StalwartError:
        return person_page(request, person.id, 502, errors=[MSG_STALWART])
    auth.get_store().revoke_person(person.id)
    request.session["flash"] = [
        "Disabled. They cannot sign in. Mail sent to them is still kept."
    ]
    return RedirectResponse(f"/setup/people/{person.id}", status_code=303)


@app.post("/setup/people/{person_id}/addresses", response_class=HTMLResponse)
def person_addresses(
    request: Request, person_id: str, extras: str = Form(""), token: str = Form("")
):
    auth.require_host(request)
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = person_or_404(st, person_id)
    try:
        _, extra = check_addresses(st, None, extras, keep_for=person.id)
        st.set_addresses(person.id, [(l, d) for _, l, d in extra])
    except AddressProblem as exc:
        return person_page(request, person.id, 400, errors=[str(exc)], extras_value=extras)
    except StalwartError:
        return person_page(request, person.id, 502, errors=[MSG_STALWART], extras_value=extras)
    # A site whose domain the person no longer has an address on goes offline
    # and loses its links, its preview and its certificate.
    kept = {a.rsplit("@", 1)[-1].lower() for a in [person.address, *(a for a, _, _ in extra)]}
    sites.sync_domain(person.id, kept)
    request.session["flash"] = ["Extra addresses saved."]
    return RedirectResponse(f"/setup/people/{person.id}", status_code=303)


@app.post("/setup/people/{person_id}/limit", response_class=HTMLResponse)
def person_limit(
    request: Request, person_id: str, limit: str = Form(""), token: str = Form("")
):
    auth.require_host(request)
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = person_or_404(st, person_id)
    address = person.address.lower()
    value = None
    if limit.strip():
        value = parse_limit(limit)
        if value is None:
            return person_page(request, person.id, 400, errors=[MSG_LIMIT])
    try:
        default, overrides, _ = read_limits(st)
    except StalwartError:
        return person_page(request, person.id, 502, errors=[MSG_STALWART])
    if value is None:
        overrides.pop(address, None)
    else:
        overrides[address] = value
    problem = write_limits(st, default, overrides)
    if problem:
        return person_page(request, person.id, 502, errors=[problem])
    request.session["flash"] = ["Daily limit saved."]
    return RedirectResponse(f"/setup/people/{person.id}", status_code=303)


MSG_DOLLARS = "Enter an amount in dollars from 0 to 1000, such as 2 or 2.50."
DOLLARS_RE = re.compile(r"^\$?(\d{1,7})(?:\.(\d{1,2}))?$")
MAX_CAP_CENTS = 100_000
MAX_STORAGE_MB = 100_000


def parse_dollars(raw: str) -> int | None:
    """Cents for an amount such as "2" or "2.50", or None when it is not 0 to $1000."""
    found = DOLLARS_RE.match(raw.strip())
    if not found:
        return None
    cents = int(found.group(1)) * 100 + int((found.group(2) or "0").ljust(2, "0"))
    return cents if cents <= MAX_CAP_CENTS else None


@app.post("/setup/people/{person_id}/site", response_class=HTMLResponse)
def person_site(
    request: Request, person_id: str, action: str = Form(""), back: str = Form(""),
    token: str = Form(""),
):
    auth.require_host(request)
    auth.check_form_token(request, token)
    person = person_or_404(get_stalwart(), person_id)
    site = sites.get(person.id)
    if action == "allow":
        sites.set_allowed(person.id, True)
        message = "Websites allowed."
        if site is not None and site.offline:
            message += " Their website stays offline until it is put online."
    elif action == "forbid":
        sites.set_allowed(person.id, False)
        message = (
            "Websites turned off for them. Their website is offline and keeps its files."
            if site is not None
            else "Websites turned off for them. They cannot turn a website on."
        )
    elif action in ("offline", "online"):
        if site is None:
            return person_page(request, person.id, 400, errors=["They have no website yet."])
        if action == "online":
            if not site.allowed:
                return person_page(request, person.id, 400, errors=["Allow websites for them first."])
            if site.domain not in person_domains(person):
                return person_page(
                    request, person.id, 400,
                    errors=[f"They no longer have an address on {site.domain}. They need to choose another domain first."],
                )
        # The host's offline also gives the draft a new preview link, so the
        # old one stops, and the person cannot put the site back online.
        sites.set_offline(person.id, action == "offline", by_host=True)
        message = (
            "Their website is offline. Its files are kept."
            if action == "offline"
            else "Their website is online."
        )
    else:
        raise HTTPException(status_code=400, detail="Unknown action.")
    request.session["flash"] = [message]
    if back == "websites":
        return RedirectResponse("/setup/websites", status_code=303)
    return RedirectResponse(f"/setup/people/{person.id}", status_code=303)


@app.post("/setup/people/{person_id}/site/cap", response_class=HTMLResponse)
def person_site_cap(request: Request, person_id: str, dollars: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    person = person_or_404(get_stalwart(), person_id)
    cents = None
    if dollars.strip():
        cents = parse_dollars(dollars)
        if cents is None:
            return person_page(request, person.id, 400, errors=[MSG_DOLLARS])
    builder.set_cap(person.id, cents)
    request.session["flash"] = ["Assistant spending limit saved."]
    return RedirectResponse(f"/setup/people/{person.id}", status_code=303)


@app.post("/setup/people/{person_id}/site/storage", response_class=HTMLResponse)
def person_site_storage(request: Request, person_id: str, mb: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    person = person_or_404(get_stalwart(), person_id)
    if sites.get(person.id) is None:
        return person_page(request, person.id, 400, errors=["They have no website yet."])
    value = None
    raw = mb.strip()
    if raw:
        if not (raw.isascii() and raw.isdigit()) or not 0 < int(raw) <= MAX_STORAGE_MB:
            return person_page(
                request, person.id, 400,
                errors=[f"Enter a whole number of MB from 1 to {MAX_STORAGE_MB}."],
            )
        value = int(raw)
    sites.set_storage_limit(person.id, value)
    request.session["flash"] = ["Storage limit saved."]
    return RedirectResponse(f"/setup/people/{person.id}", status_code=303)


@app.post("/setup/people/{person_id}/delete", response_class=HTMLResponse)
def person_delete(
    request: Request, person_id: str, confirm: str = Form(""), token: str = Form("")
):
    auth.require_host(request)
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = person_or_404(st, person_id)
    address = person.address.lower()
    if confirm.strip().lower() != address:
        return person_page(
            request,
            person.id,
            400,
            errors=[f"Type {person.address} in the box to delete this person."],
        )
    # Links go first, so a link cannot be used while the person is removed.
    auth.get_store().drop_invites(person.id)
    try:
        st.destroy_person(person.id)
    except StalwartError:
        return person_page(request, person.id, 502, errors=[MSG_STALWART])
    auth.get_store().revoke_person(person.id)
    sites.remove(person.id)
    notes = [MSG_REMOVED]
    try:
        default, overrides, stored = read_limits(st)
        if address in overrides:
            overrides.pop(address)
            problem = write_limits(st, default, overrides)
            if problem:
                notes.append(f"Their daily limit is still stored. {problem}")
    except StalwartError:
        notes.append(f"Their daily limit may still be stored. {MSG_LIMIT_SAVE}")
    request.session["flash"] = notes
    return RedirectResponse("/setup/people", status_code=303)


# ---- websites -------------------------------------------------------------------

MOC_MODE = os.environ.get("MOC_MODE", "")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}$")
RESETS = {"daily": "a day", "weekly": "a week", "monthly": "a month"}
MSG_PROXY_NAMES = (
    "Websites need your web server to pass these names on. "
    "Run sudo mocmail certificate for the lines to add."
)
SITE_CSP = (
    "default-src 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
)


def key_line() -> str:
    """One line about the OpenRouter key's own limit. Calls OpenRouter."""
    status = builder.key_status()
    if status is None:
        return "Could not reach OpenRouter."
    limit, left = status.get("limit"), status.get("limit_remaining")
    if limit is None:
        return "OpenRouter key: no limit set"
    try:
        limit, left = float(limit), float(left if left is not None else limit)
    except (TypeError, ValueError):
        return "Could not reach OpenRouter."
    reset = RESETS.get(status.get("limit_reset") or "", "")
    return f"OpenRouter key limit: ${dollars(limit)}{' ' + reset if reset else ''}, ${dollars(left)} left"


def proxy_check(rows: list[dict]) -> str:
    """Behind another web server only: does a published site answer?"""
    live = next((r["host"] for r in rows if r["serving"]), None)
    if live is None:
        return MSG_PROXY_NAMES
    try:
        resp = httpx.get(f"https://{live}/", timeout=5, follow_redirects=False)
        ok = resp.headers.get("content-security-policy") == SITE_CSP
    except httpx.HTTPError:
        ok = False
    if ok:
        return f"{live} answers."
    return f"{live} did not answer. {MSG_PROXY_NAMES}"


def websites_page(
    request: Request, status: int = 200, errors=(), model_value: str | None = None,
    lookups: bool = True,
):
    """lookups=False skips the calls to OpenRouter and the site check (for a
    page shown again after a refused form)."""
    store = auth.get_store()
    key_saved = bool(store.get(builder.KEY_SETTING))
    model = store.get(builder.MODEL_SETTING) or ""
    try:
        names = {p.id: p.name or p.address for p in get_stalwart().people()}
    except StalwartError:
        names = {}
        errors = [*errors, "Could not read people from the mail server."]
    totals = builder.month_totals()
    rows = []
    for site in sites.all_sites():
        rows.append({
            "person_id": site.person_id,
            "person": names.get(site.person_id, site.person_id),
            "host": f"{site.name}.{site.domain}",
            "state": site_state_text(site),
            "serving": site.live_version is not None and not site.offline and site.allowed
            and not site.lost_domain,
            "offline": site.offline,
            "allowed": site.allowed,
            "spent": dollars(totals.get(site.person_id, 0) / 1_000_000),
            "cap": dollars(builder.cap_cents(site.person_id) / 100),
        })
    return page(
        request,
        "websites.html",
        status=status,
        builder_on=builder.is_on(),
        key_saved=key_saved,
        model=model,
        model_value=model_value if model_value is not None else (model or builder.DEFAULT_MODEL),
        key_line=key_line() if key_saved and lookups else "",
        default_cap=dollars(builder.default_cap_cents() / 100),
        rows=rows,
        proxy_line=proxy_check(rows) if MOC_MODE == "behind-proxy" and lookups else "",
        errors=list(errors),
    )


@app.get("/setup/websites", response_class=HTMLResponse)
def websites(request: Request):
    auth.require_host(request)
    return websites_page(request)


@app.post("/setup/websites/key", response_class=HTMLResponse)
def websites_key(request: Request, key: str = Form(""), model: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    store = auth.get_store()
    key, model = key.strip(), model.strip() or builder.DEFAULT_MODEL
    if not MODEL_RE.match(model):
        return websites_page(
            request, 400, errors=[f"Enter a model name such as {builder.DEFAULT_MODEL}."],
            model_value=model[:200], lookups=False,
        )
    if key:
        if len(key) > 300 or any(c.isspace() for c in key) or not key.isascii():
            return websites_page(
                request, 400, errors=["That does not look like an OpenRouter key."],
                model_value=model, lookups=False,
            )
        store.set(builder.KEY_SETTING, key)
    elif not store.get(builder.KEY_SETTING):
        return websites_page(request, 400, errors=["Paste an OpenRouter key."], model_value=model,
                             lookups=False)
    store.set(builder.MODEL_SETTING, model)
    request.session["flash"] = ["Key saved." if key else "Model saved."]
    return RedirectResponse("/setup/websites", status_code=303)


@app.post("/setup/websites/cap", response_class=HTMLResponse)
def websites_cap(request: Request, dollars: str = Form(""), token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    cents = parse_dollars(dollars)
    if cents is None:
        return websites_page(request, 400, errors=[MSG_DOLLARS], lookups=False)
    auth.get_store().set(builder.CAP_SETTING, str(cents))
    request.session["flash"] = ["Spending limit saved."]
    return RedirectResponse("/setup/websites", status_code=303)


@app.post("/setup/websites/off", response_class=HTMLResponse)
def websites_off(request: Request, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    auth.get_store().delete(builder.KEY_SETTING)
    request.session["flash"] = ["The builder is off. The key is removed."]
    return RedirectResponse("/setup/websites", status_code=303)


# ---- blocked addresses ---------------------------------------------------------

BLOCK_REASONS = {
    "authFailure": "Too many wrong passwords",
    "rcptToFailure": "Too many messages to unknown addresses",
    "loitering": "Too many connections left open",
    "portScanning": "Probing the server",
    "manual": "Blocked by hand",
    "other": "Other",
}


def show_time(value: str | None) -> str:
    if not value:
        return ""
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def blocked_rows(st: Stalwart) -> list[dict]:
    rows = []
    for b in st.blocked_ips():
        rows.append(
            {
                "id": b.get("id", ""),
                "address": b.get("address", ""),
                "reason": BLOCK_REASONS.get(b.get("reason"), b.get("reason") or ""),
                "since": show_time(b.get("createdAt")),
                "ends": show_time(b.get("expiresAt")) or "Never",
            }
        )
    return sorted(rows, key=lambda r: r["since"], reverse=True)


RELOAD_PENDING_KEY = "blocked_reload_pending"
MSG_UNBLOCK_PENDING = "Unblocked, but the mail server has not applied it yet."


@app.post("/setup/blocked/{block_id}/unblock")
def unblock(request: Request, block_id: str, token: str = Form("")):
    auth.require_host(request)
    auth.check_form_token(request, token)
    if not ID_RE.match(block_id):
        raise HTTPException(status_code=404, detail="No such block.")
    st = get_stalwart()
    try:
        if block_id not in {b.get("id") for b in st.blocked_ips()}:
            raise HTTPException(status_code=404, detail="No such block.")
        st.unblock_ip(block_id)
    except ReloadPending:
        # The setup page shows MSG_UNBLOCK_PENDING with a Try again button.
        request.session[RELOAD_PENDING_KEY] = True
        return RedirectResponse("/setup", status_code=303)
    except StalwartError:
        request.session["flash"] = [MSG_STALWART]
        return RedirectResponse("/setup", status_code=303)
    # The mail server applied this unblock, and with it any earlier one.
    request.session.pop(RELOAD_PENDING_KEY, None)
    request.session["flash"] = ["Unblocked."]
    return RedirectResponse("/setup", status_code=303)


@app.post("/setup/blocked/reload")
def unblock_reload(request: Request, token: str = Form("")):
    """Try again to make the mail server apply removed blocks."""
    auth.require_host(request)
    auth.check_form_token(request, token)
    try:
        get_stalwart().reload_blocked_ips()
    except StalwartError:
        # The setup page shows MSG_UNBLOCK_PENDING with a Try again button.
        request.session[RELOAD_PENDING_KEY] = True
        return RedirectResponse("/setup", status_code=303)
    request.session.pop(RELOAD_PENDING_KEY, None)
    request.session["flash"] = ["Unblocked."]
    return RedirectResponse("/setup", status_code=303)


# ---- invite page and person page ---------------------------------------------

PERSON_KEY = "person"
PERSON_SECONDS = sso.LIFETIME
MSG_LINK_EXPIRED = (
    "This link has expired or was already used."
    " Ask the person who invited you for a new one."
)
MSG_LINK_FAILED = (
    "Your password could not be saved and this link is now used up."
    " Ask the person who invited you for a new link."
)
MSG_NO_MATCH = "That address and password do not match."
MSG_SAME_AS_ADDRESS = "Choose a password that is not your address."
MSG_NOT_SAVED = "The mail server did not save the new password. Try again."
MSG_CHECK_FAILED = "Could not reach the mail server. Try again."
MSG_SHARE_SELF = "That is your own address."
MSG_SHARE_NOBODY = "No one here has that address."
MSG_SHARE_LEVEL = "Choose View or Edit."
MSG_SHARE_FAILED = "The mail server did not accept the change. Try again."
MSG_SHARES_UNREAD = "Could not read who can see your calendar."


def password_problem(password: str, password2: str, address: str) -> str | None:
    if password != password2:
        return auth.MSG_MISMATCH
    if len(password) < auth.MIN_PASSWORD:
        return auth.MSG_SHORT
    if password.strip().lower() == address.lower():
        return MSG_SAME_AS_ADDRESS
    return None


def invite_target(st: Stalwart, token: str):
    """The person a usable link belongs to, or None. Uses nothing up."""
    person_id = auth.get_store().invite_person(token)
    if not person_id:
        return None
    try:
        person = st.person(person_id)
    except StalwartError as exc:
        if exc.type == "notFound":
            return None
        raise HTTPException(status_code=502, detail=MSG_CHECK_FAILED)
    if is_hidden(person):
        return None
    return person


def expired_page(request: Request):
    return page(request, "invite.html", status=410, expired=True)


@app.get("/invite/{link}", response_class=HTMLResponse)
def invite(request: Request, link: str):
    person = invite_target(get_stalwart(), link)
    if not person:
        return expired_page(request)
    return page(request, "invite.html", person=person, link=link)


@app.post("/invite/{link}", response_class=HTMLResponse)
def invite_accept(
    request: Request,
    link: str,
    password: str = Form(""),
    password2: str = Form(""),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = invite_target(st, link)
    if not person:
        return expired_page(request)
    problem = password_problem(password, password2, person.address)
    if problem:
        return page(
            request, "invite.html", status=400, person=person, link=link, error=problem
        )
    attempt = auth.reserve_attempt(auth.client_address(request))
    if attempt is None:
        return page(
            request,
            "invite.html",
            status=429,
            person=person,
            link=link,
            error=auth.MSG_RATE_LIMITED,
        )
    taken = auth.get_store().take_invite(link)
    if taken != person.id:
        return expired_page(request)
    auth.release_attempt(attempt)
    try:
        st.set_password(person.id, password)
    except StalwartError:
        return page(request, "invite.html", status=502, failed=True, message=MSG_LINK_FAILED)
    auth.get_store().revoke_person(person.id)
    return member_login(request, person, password)


def end_person_session(request: Request) -> None:
    previous = request.session.pop(PERSON_KEY, None)
    request.session.pop("webmail_handoff", None)
    if previous and previous.get("link"):
        auth.get_store().revoke_link(previous["link"])


def start_person_session(request: Request, handoff: sso.Handoff) -> None:
    # Rotate only the member identity. A host sign-in remains independent.
    end_person_session(request)
    request.session[PERSON_KEY] = {
        "address": handoff.address.lower(),
        "id": handoff.person_id,
        "since": int(time.time()),
        "link": handoff.link,
    }


def member_login(request: Request, person, password: str) -> RedirectResponse:
    link = auth.get_store().new_link(person.id, PERSON_SECONDS)
    handoff = sso.Handoff(person.address, person.id, link, password)
    start_person_session(request, handoff)
    request.session["webmail_handoff"] = sso.issue(handoff)
    return RedirectResponse("/me/sso", status_code=303)


@app.get("/me/sso")
def open_webmail_session(request: Request):
    code = request.session.pop("webmail_handoff", None)
    if not code or not session_identity(request):
        return RedirectResponse("/me", status_code=303)
    nonce = secrets.token_urlsafe(24)
    return templates.TemplateResponse(
        request, "webmail_handoff.html",
        {"code": code, "webmail": sso.WEBMAIL, "nonce": nonce},
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "origin",
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'self'; script-src 'nonce-{nonce}'; "
                f"form-action {sso.WEBMAIL} 'self'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


@app.post("/internal/sso/redeem")
def webmail_redeem(request: Request, code: str = Form("")):
    sso.check_peer(request)
    handoff = sso.take(code, for_webmail=True)
    return sso.response(address=handoff.address, password=handoff.password,
                        link=handoff.link, person_id=handoff.person_id)


@app.post("/internal/sso/issue")
def webmail_issue(request: Request, address: str = Form("")):
    """Roundcube sends the username from a successful IMAP login."""
    sso.check_peer(request)
    try:
        person = get_stalwart().find_by_address(address)
    except StalwartError:
        raise HTTPException(502, MSG_CHECK_FAILED)
    if not person or is_hidden(person) or not person.has_password:
        raise HTTPException(403, MSG_NO_MATCH)
    link = auth.get_store().new_link(person.id, PERSON_SECONDS)
    code = sso.issue(sso.Handoff(person.address, person.id, link))
    return sso.response(code=code, link=link, person_id=person.id)


@app.post("/me/sso")
def complete_member_session(request: Request, moc_code: str = Form("")):
    if request.headers.get("origin") != sso.WEBMAIL:
        raise HTTPException(403, auth.MSG_EXPIRED)
    handoff = sso.take(moc_code, for_webmail=False)
    start_person_session(request, handoff)
    return RedirectResponse(f"{sso.WEBMAIL}/?_task=mail&_moc=continue", status_code=303)


@app.post("/internal/sso/check")
def webmail_session(request: Request, link: str = Form(""), person_id: str = Form("")):
    sso.check_peer(request)
    return sso.response(active=auth.get_store().link_active(link, person_id))


@app.post("/internal/sso/logout")
def webmail_logout(request: Request, link: str = Form("")):
    sso.check_peer(request)
    auth.get_store().revoke_link(link)
    return sso.response(active=False)


def session_identity(request: Request) -> tuple[str, str] | None:
    """The (address, account id) saved in the person session, or None."""
    value = request.session.get(PERSON_KEY)
    if not isinstance(value, dict):
        return None
    address, person_id, since = value.get("address"), value.get("id"), value.get("since")
    if (
        not isinstance(address, str)
        or not isinstance(person_id, str)
        or not isinstance(since, int)
    ):
        request.session.pop(PERSON_KEY, None)
        return None
    if (
        not 0 <= time.time() - since < PERSON_SECONDS
        or not auth.get_store().link_active(value.get("link", ""), person_id)
    ):
        request.session.pop(PERSON_KEY, None)
        return None
    return address, person_id


def signed_in_person(request: Request, st: Stalwart):
    """The signed-in person, read again from the mail server, or None."""
    identity = session_identity(request)
    if not identity:
        return None
    address, person_id = identity
    try:
        person = next(
            (p for p in st.people() if p.address.lower() == address), None
        )
    except StalwartError:
        raise HTTPException(status_code=502, detail=MSG_CHECK_FAILED)
    # A different account id means the person was deleted and someone new
    # now holds the address.
    if (
        not person
        or person.id != person_id
        or is_hidden(person)
        or not person.has_password
    ):
        request.session.pop(PERSON_KEY, None)
        return None
    return person


def require_person(request: Request, st: Stalwart):
    person = signed_in_person(request, st)
    if not person:
        raise HTTPException(status_code=303, headers={"Location": "/me"})
    return person


def person_domains(person) -> list[str]:
    """Domains the person has an address on, first address first, no repeats."""
    result: list[str] = []
    for address in [person.address, *person.extra_addresses]:
        domain = address.rsplit("@", 1)[-1].lower()
        if domain not in result:
            result.append(domain)
    return result


def show_date(epoch: int) -> str:
    moment = datetime.fromtimestamp(epoch, timezone.utc)
    return f"{moment.day} {moment:%b %Y}"


def dollars(amount: float) -> str:
    return f"{amount:,.2f}"


def site_context(person) -> dict:
    """What the Website section of /me shows."""
    site = sites.get(person.id)
    domains = person_domains(person)
    context = {
        "site": site,
        "site_domains": domains,
        "site_name_default": person.address.split("@", 1)[0].lower(),
        "site_url": None,
        "preview_url": None,
        "site_state": "",
        "site_lost_domain": False,
        "usage_mb": 0,
        "limit_mb": 0,
        "builder_on": False,
        "spent": "0.00",
        "cap": "0.00",
        "site_photos": [],
    }
    if site is None:
        if not sites.is_allowed(person.id):
            # The host turned websites off before the person had one.
            context["site"] = sites.Site(person.id, "", "", None, True, "", False)
        return context
    context["builder_on"] = site.allowed and builder.is_on()
    if context["builder_on"]:
        context["spent"] = dollars(builder.spent_microdollars(person.id) / 1_000_000)
        context["cap"] = dollars(builder.cap_cents(person.id) / 100)
    if not site.lost_domain and site.domain not in domains:
        sites.sync_domain(person.id, domains, restore=False)
        site = sites.get(person.id)
        context["site"] = site
    host = f"{site.name}.{site.domain}"
    context["site_url"] = f"https://{host}/"
    if not site.lost_domain:
        context["preview_url"] = f"https://{host}/.draft/{site.preview_token}/"
    context["site_lost_domain"] = site.domain not in domains
    context["usage_mb"] = round(sites.usage_bytes(person.id) / (1024 * 1024), 1)
    context["limit_mb"] = sites.storage_limit(person.id) // (1024 * 1024)
    if site.allowed:
        context["site_photos"] = [
            {"name": p["name"], "kb": max(1, round(p["bytes"] / 1024))}
            for p in uploads.list_uploads(person.id, sizes=False)
        ]
    if site.offline_by_host:
        context["site_state"] = "offline, taken offline by your host"
    elif site.lost_domain:
        context["site_state"] = "offline, no address on its domain"
    elif site.offline:
        context["site_state"] = "offline"
    elif site.live_version is None:
        context["site_state"] = "draft, not published yet"
    else:
        published = dict(sites.versions(person.id)).get(site.live_version)
        when = f", published {show_date(published)}" if published else ""
        context["site_state"] = f"live{when}"
    return context


def me_page(request: Request, person, status: int = 200, **context):
    context.update({k: v for k, v in site_context(person).items() if k not in context})
    try:
        shares, shares_error = (
            calendar_shares(STALWART_URL, STALWART_ADMIN_USER, STALWART_ADMIN_SECRET, person.address),
            "",
        )
    except StalwartError:
        shares, shares_error = [], MSG_SHARES_UNREAD
    return page(
        request,
        "me.html",
        status=status,
        person=person,
        hostname=MOC_HOSTNAME,
        webmail_hostname=MOC_WEBMAIL_HOSTNAME,
        shares=shares,
        shares_error=shares_error,
        notices=context.pop("notices", []),
        **context,
    )


@app.post("/internal/webmail-login-check")
def webmail_login_check(request: Request, client: str = Form("")):
    """Called by webmail's own container before every sign-in is tried.

    The webmail container sends the real client address. It counts for that
    address, 10 in 15 minutes, with a key apart from the host and /me keys,
    and is never released: webmail cannot say here whether the password was
    right. Only webmail's fixed address may call this. Webmail's requests do
    not come through Caddy, so request.client is the real peer. Caddy answers
    404 to /internal/* from outside.
    """
    sso.check_peer(request)
    try:
        address = str(ipaddress.ip_address(client.strip()))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found.")
    attempt = auth.reserve_attempt("webmail:" + address)
    if attempt is None:
        return PlainTextResponse(
            "Too many sign-in attempts. Try again in a few minutes.", status_code=429
        )
    return Response(status_code=204)


@app.post("/internal/webmail-name")
def webmail_name(request: Request, address: str = Form("")):
    """Called by webmail when it creates a person's first sending identity,
    after their password was accepted. Answers the display name the host gave
    that person on the setup page, as plain text, so their mail does not go
    out with an address and no name. Empty when there is none. Only webmail's
    fixed address may call this.
    """
    sso.check_peer(request)
    person = get_stalwart().find_by_address(address)
    if not person or is_hidden(person):
        return PlainTextResponse("")
    return PlainTextResponse(person.display_name.strip()[:200])


@app.get("/internal/sites/allowed")
def sites_allowed(request: Request, domain: str = ""):
    """Caddy asks this before it gets a certificate for a name. 200 for a site
    a person turned on or a domain the host chose, 404 for anything else.
    """
    sso.check_caddy(request)
    if not sites.host_allowed(domain):
        raise HTTPException(404, "Not found.")
    return PlainTextResponse("ok")


@app.get("/me", response_class=HTMLResponse)
def me(request: Request):
    person = signed_in_person(request, get_stalwart())
    if not person:
        return page(request, "me_login.html")
    notices = []
    if request.query_params.get("webmail") == "unavailable":
        notices.append("You signed in here, but webmail could not sign you in. Try opening webmail again.")
    return me_page(request, person, notices=notices)


@app.post("/me/login", response_class=HTMLResponse)
def me_login(
    request: Request,
    address: str = Form(""),
    password: str = Form(""),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    attempt = auth.reserve_attempt(auth.client_address(request))
    if attempt is None:
        return page(
            request, "me_login.html", status=429, error=auth.MSG_RATE_LIMITED, address=address
        )
    address = address.strip().lower()

    def refuse():
        return page(request, "me_login.html", status=403, error=MSG_NO_MATCH, address=address)

    if not ADDRESS_RE.match(address) or not password:
        return refuse()
    st = get_stalwart()
    try:
        if not st.check_password(address, password):
            return refuse()
        person = st.find_by_address(address)
    except StalwartError:
        # The mail server failed, the password was not judged: do not charge
        # an attempt for that.
        auth.release_attempt(attempt)
        return page(
            request, "me_login.html", status=502, error=MSG_CHECK_FAILED, address=address
        )
    if not person or is_hidden(person):
        return refuse()
    auth.release_attempt(attempt)
    return member_login(request, person, password)


@app.post("/me/signout")
def me_signout(request: Request, token: str = Form("")):
    auth.check_form_token(request, token)
    end_person_session(request)
    return RedirectResponse("/me", status_code=303)


@app.get("/me/profile.mobileconfig")
def me_profile(request: Request):
    person = require_person(request, get_stalwart())
    body = apple_profile.profile(person.address, person.name, MOC_HOSTNAME)
    return Response(
        body,
        media_type="application/x-apple-aspen-config",
        headers={
            "Content-Disposition": f'attachment; filename="{person.address}.mobileconfig"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/me/password", response_class=HTMLResponse)
def me_password(
    request: Request,
    current: str = Form(""),
    password: str = Form(""),
    password2: str = Form(""),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = require_person(request, st)
    problem = password_problem(password, password2, person.address)
    if problem:
        return me_page(request, person, 400, password_error=problem)
    attempt = auth.reserve_attempt(auth.client_address(request))
    if attempt is None:
        return me_page(request, person, 429, password_error=auth.MSG_RATE_LIMITED)
    try:
        if not st.check_password(person.address, current):
            return me_page(request, person, 403, password_error=auth.MSG_WRONG_PASSWORD)
    except StalwartError:
        # The password was not judged: do not charge an attempt for that.
        auth.release_attempt(attempt)
        return me_page(request, person, 502, password_error=MSG_CHECK_FAILED)
    auth.release_attempt(attempt)
    try:
        st.set_password(person.id, password)
    except StalwartError:
        return me_page(request, person, 502, password_error=MSG_NOT_SAVED)
    request.session["flash"] = [
        "Password changed. Your devices ask for the new password the next time they check for mail."
    ]
    auth.get_store().revoke_person(person.id)
    return member_login(request, person, password)


@app.post("/me/share", response_class=HTMLResponse)
def me_share(
    request: Request,
    other: str = Form(""),
    level: str = Form(""),
    password: str = Form(""),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    st = get_stalwart()
    # The person's own address comes only from the session.
    person = require_person(request, st)

    def refuse(message: str, status: int = 400):
        return me_page(
            request, person, status, share_error=message, share_other=other, share_level=level
        )

    if level not in ("view", "edit"):
        return refuse(MSG_SHARE_LEVEL)
    try:
        domain_ids = {d.name.lower(): d.id for d in st.domains()}
        address, _, _ = parse_address(other, domain_ids)
        target = st.find_by_address(address)
    except AddressProblem as exc:
        return refuse(str(exc))
    except StalwartError:
        return refuse(MSG_CHECK_FAILED, 502)
    if target and target.id == person.id:
        return refuse(MSG_SHARE_SELF)
    if not target or is_hidden(target):
        return refuse(MSG_SHARE_NOBODY)
    attempt = auth.reserve_attempt(auth.client_address(request))
    if attempt is None:
        return refuse(auth.MSG_RATE_LIMITED, 429)
    try:
        share_calendar(STALWART_URL, person.address, password, target.address, level == "edit")
    except WrongPassword:
        return refuse(auth.MSG_WRONG_PASSWORD, 403)
    except StalwartError:
        auth.release_attempt(attempt)
        return refuse(MSG_SHARE_FAILED, 502)
    auth.release_attempt(attempt)
    what = "see and change" if level == "edit" else "see"
    request.session["flash"] = [f"{target.address} can now {what} your calendar."]
    return RedirectResponse("/me", status_code=303)


@app.post("/me/unshare", response_class=HTMLResponse)
def me_unshare(
    request: Request,
    other: str = Form(""),
    password: str = Form(""),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    st = get_stalwart()
    # The person's own address comes only from the session.
    person = require_person(request, st)
    # The other person may have been deleted since, so only the form is checked.
    other = other.strip().lower()

    def refuse(message: str, status: int = 400):
        return me_page(request, person, status, unshare_error=message, unshare_other=other)

    if not ADDRESS_RE.match(other) or other == person.address.lower():
        return refuse(MSG_SHARE_NOBODY)
    attempt = auth.reserve_attempt(auth.client_address(request))
    if attempt is None:
        return refuse(auth.MSG_RATE_LIMITED, 429)
    try:
        unshare_calendar(STALWART_URL, person.address, password, other)
    except WrongPassword:
        return refuse(auth.MSG_WRONG_PASSWORD, 403)
    except StalwartError:
        auth.release_attempt(attempt)
        return refuse(MSG_SHARE_FAILED, 502)
    auth.release_attempt(attempt)
    request.session["flash"] = [f"{other} can no longer see your calendar."]
    return RedirectResponse("/me", status_code=303)


# ---- website -------------------------------------------------------------------

MSG_SITE_OFF = sites.MSG_FORBIDDEN
MSG_SITE_LOST_DOMAIN = (
    "Choose a domain you have an address on before you put your website online."
)


def mail_domain_names(st: Stalwart) -> list[str]:
    return [d.name.lower() for d in st.domains()]


def site_error(request: Request, person, message: str | list[str], status: int = 400, **extra):
    errors = [message] if isinstance(message, str) else list(message)
    return me_page(request, person, status, site_errors=errors, **extra)


def site_done(request: Request, message: str | list[str]) -> RedirectResponse:
    request.session["flash"] = [message] if isinstance(message, str) else list(message)
    return RedirectResponse("/me#website", status_code=303)


def allowed_site(person):
    """The person's site, or a SiteError when there is none or the host turned it off."""
    site = sites.get(person.id)
    if site is None:
        raise sites.SiteError("You have no website yet.")
    if not site.allowed:
        raise sites.SiteError(MSG_SITE_OFF)
    return site


@app.post("/me/site/on", response_class=HTMLResponse)
def me_site_on(
    request: Request, name: str = Form(""), domain: str = Form(""), token: str = Form("")
):
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = require_person(request, st)
    name, domain = name.strip().lower(), domain.strip().lower()
    try:
        site = sites.turn_on(
            person.id, name, domain, person.display_name or person.name,
            person_domains(person), mail_domain_names(st),
        )
    except sites.SiteError as exc:
        return site_error(request, person, str(exc), site_name_value=name)
    except StalwartError:
        return site_error(request, person, MSG_STALWART, 502, site_name_value=name)
    return site_done(
        request, f"Your website is on at {site.name}.{site.domain}. It is a draft until you publish it."
    )


@app.post("/me/site/rename", response_class=HTMLResponse)
def me_site_rename(
    request: Request, name: str = Form(""), domain: str = Form(""), token: str = Form("")
):
    auth.check_form_token(request, token)
    st = get_stalwart()
    person = require_person(request, st)
    name, domain = name.strip().lower(), domain.strip().lower()
    try:
        old = allowed_site(person)
        site = sites.rename(
            person.id, name, domain, person_domains(person), mail_domain_names(st)
        )
        if (site.name, site.domain) == (old.name, old.domain):
            return site_done(request, "Your website keeps its name.")
    except sites.SiteError as exc:
        return site_error(request, person, str(exc), site_name_value=name)
    except StalwartError:
        return site_error(request, person, MSG_STALWART, 502, site_name_value=name)
    return site_done(
        request, f"Your website is now at {site.name}.{site.domain}. The old name no longer works."
    )


@app.post("/me/site/publish", response_class=HTMLResponse)
def me_site_publish(request: Request, token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        site = allowed_site(person)
        sites.publish(person.id)
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    if site.offline:
        return site_done(request, "Published. Your website stays offline until you put it online.")
    return site_done(request, "Published. Your website is live.")


@app.post("/me/site/offline", response_class=HTMLResponse)
def me_site_offline(request: Request, token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        allowed_site(person)
        sites.set_offline(person.id, True)
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    return site_done(request, "Your website is offline.")


@app.post("/me/site/online", response_class=HTMLResponse)
def me_site_online(request: Request, token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        site = allowed_site(person)
        if site.domain not in person_domains(person):
            raise sites.SiteError(MSG_SITE_LOST_DOMAIN)
        sites.set_offline(person.id, False)
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    return site_done(request, "Your website is online.")


@app.post("/me/site/photo", response_class=HTMLResponse)
def me_site_photo(
    request: Request,
    file: list[UploadFile] = File(default=[]),
    token: str = Form(""),
):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        allowed_site(person)
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    chosen = [f for f in file if f.filename]
    if not chosen:
        return site_error(request, person, "Choose at least one photo.")
    saved, problems = 0, []
    for item in chosen:
        data = item.file.read(uploads.MAX_PHOTO_BYTES + 1)
        try:
            uploads.save_photo(person.id, item.filename, data)
            saved += 1
        except sites.SiteError as exc:
            problems.append(f"{item.filename}: {exc}")
    if problems:
        notes = [f"Added {saved} of {len(chosen)} photos."] if saved else []
        return site_error(request, person, problems, notices=notes)
    return site_done(request, f"Added {saved} photo{'' if saved == 1 else 's'}.")


@app.post("/me/site/photo/delete", response_class=HTMLResponse)
def me_site_photo_delete(request: Request, name: str = Form(""), token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        allowed_site(person)
        uploads.delete_photo(person.id, name)
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    return site_done(request, f"Deleted {name}.")


@app.post("/me/site/zip", response_class=HTMLResponse)
def me_site_zip(
    request: Request, file: UploadFile | None = File(default=None), token: str = Form("")
):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        allowed_site(person)
        if file is None or not file.filename:
            raise sites.SiteError("Choose a zip file.")
        skipped = uploads.import_zip(person.id, file.file.read(uploads.MAX_ZIP_BYTES + 1))
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    notes = ["Your draft now holds the files from your zip."]
    if skipped:
        notes.append("Skipped: " + ", ".join(skipped))
    return site_done(request, notes)


@app.get("/me/site/versions", response_class=HTMLResponse)
def me_site_versions(request: Request):
    person = require_person(request, get_stalwart())
    site = sites.get(person.id)
    if site is None:
        return RedirectResponse("/me#website", status_code=303)
    rows = [
        {"number": n, "date": show_date(when), "live": n == site.live_version}
        for n, when in sites.versions(person.id)
    ]
    return page(request, "me_site_versions.html", site=site, rows=rows, person=person)


@app.post("/me/site/putback", response_class=HTMLResponse)
def me_site_putback(request: Request, version: str = Form(""), token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    try:
        site = allowed_site(person)
        if not version.isdigit():
            raise sites.SiteError("That version no longer exists.")
        sites.put_back(person.id, int(version))
    except sites.SiteError as exc:
        return site_error(request, person, str(exc))
    if site.offline:
        return site_done(
            request,
            f"Version {int(version)} is back as your newest version. "
            "Your website stays offline until you put it online.",
        )
    return site_done(request, f"Version {int(version)} is live again.")


def builder_page(request: Request, person, site, status: int = 200, **context):
    state, message = builder.run_state(person.id)
    spent = builder.spent_microdollars(person.id)
    cap = builder.cap_cents(person.id)
    return page(
        request,
        "me_builder.html",
        status=status,
        site=site,
        preview_url=None if site.lost_domain
        else f"https://{site.name}.{site.domain}/.draft/{site.preview_token}/",
        turns=builder.history(person.id),
        state=state,
        run_message=message if state in ("stopped", "failed") else "",
        spent=dollars(spent / 1_000_000),
        cap=dollars(cap / 100),
        at_cap=builder._limit_message() if spent >= cap * builder.MICRODOLLARS_PER_CENT else "",
        max_chars=builder.MAX_MESSAGE_CHARS,
        errors=context.pop("errors", []),
        text_value=context.pop("text_value", ""),
        person=person,
        **context,
    )


def builder_site(person):
    """The site for the conversation page, or None to send the person to /me."""
    site = sites.get(person.id)
    if site is None or not site.allowed or not builder.is_on():
        return None
    return site


@app.get("/me/site/builder", response_class=HTMLResponse)
def me_builder(request: Request):
    person = require_person(request, get_stalwart())
    site = builder_site(person)
    if site is None:
        return RedirectResponse("/me#website", status_code=303)
    return builder_page(request, person, site)


@app.post("/me/site/builder", response_class=HTMLResponse)
def me_builder_send(request: Request, text: str = Form(""), token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    site = builder_site(person)
    if site is None:
        return RedirectResponse("/me#website", status_code=303)
    try:
        builder.start_run(person.id, person.display_name or person.name, text)
    except builder.BuilderError as exc:
        busy = str(exc) == builder.MSG_BUSY
        return builder_page(
            request, person, site, 409 if busy else 400,
            errors=[str(exc)], text_value=text[: builder.MAX_MESSAGE_CHARS],
        )
    return RedirectResponse("/me/site/builder", status_code=303)


@app.post("/me/site/builder/clear", response_class=HTMLResponse)
def me_builder_clear(request: Request, token: str = Form("")):
    auth.check_form_token(request, token)
    person = require_person(request, get_stalwart())
    site = builder_site(person)
    if site is None:
        return RedirectResponse("/me#website", status_code=303)
    try:
        builder.clear(person.id)
    except builder.BuilderError as exc:
        return builder_page(request, person, site, 409, errors=[str(exc)])
    return RedirectResponse("/me/site/builder", status_code=303)
