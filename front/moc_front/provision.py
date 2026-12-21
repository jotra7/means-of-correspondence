"""First-run Stalwart setup, run by mocmail.

    python -m moc_front.provision bootstrap   first-run setup (once only)
    python -m moc_front.provision configure   settings; safe to run again
    python -m moc_front.provision certificate ask for the mail certificate;
                                              run only once port 80 reaches
                                              Stalwart; safe to run again
    python -m moc_front.provision setup-code  new one-time setup code
    python -m moc_front.provision counts      print the number of people and domains
    python -m moc_front.provision reset-host-password
                                              delete the host password and print
                                              a new one-time setup code

mocmail runs each one with `docker compose run --rm front`. None of them
prints a secret, except setup-code and reset-host-password, which print the
new code once so that mocmail can show it to the host.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sys
import time

from .stalwart import Stalwart, StalwartError, is_hidden
from .store import Store

STALWART_URL = os.environ.get("STALWART_URL", "http://stalwart:8080")
SECRETS_FILE = "/opt/mocmail/secrets.env"
SIEVE_FILE = "/moc/stalwart/from-header.sieve"
SCRIPT_NAME = "from-header"
SETUP_CODE_KEY = "setup_code_hash"
HOST_PASSWORD_KEY = "host_password_hash"
SETUP_CODE_WORDS = 8

WORDS = """
    able acid acorn actor adult after agent alarm album alley amber angle
    ankle apple april apron arena argue arrow atlas attic audio aunt award
    bacon badge baker banjo barn basin batch beach beard bench berry bird
    blade blank blast blend bloom board boat bonus book boost booth bread
    brick bride brush bucket cabin cable cactus camel candy canoe cargo
    carpet castle cedar chalk chart chess chief chili chord cider cliff
    clock cloud clover coach coast cobra cocoa comet coral couch cover
    crane crayon crisp crown cubic curve daisy dance delta denim desk diary
    dingo dodge dolphin donut dragon drama dream drum eagle easel echo
    elbow ember empty engine equal fable fabric falcon feast fence ferry
    fiber field finch flame flute focus forest fossil frost fruit gable
    galaxy garden garlic gecko giant ginger glass globe glove goose grain
    grape gravel guitar habit harbor hazel heron hollow honey hotel igloo
    inch island ivory jacket jelly jewel jungle kayak kettle kite koala
    ladder lake lamp lemon lever lily linen lobby lotus lunar magnet mango
    maple marble meadow melon metal mint mirror moose mosaic motor mule
    museum napkin nectar needle nickel noble north oasis ocean olive onion
    orbit otter oven owl paddle panda paper parrot pasta peach pebble
    pepper piano pilot pine planet plum pocket polar pony poppy pretzel
    prism pumpkin puzzle quail quartz quilt rabbit radar radio raven ribbon
    river robin rocket rose ruby saddle salad salmon sandal scarf shell
    silver sketch sled snow sofa solar spark spoon squid stamp stone sugar
    summit swan table tango teapot tiger toast token topaz tulip tunnel
    turtle velvet violin wagon walnut whale willow window winter yacht zebra
""".split()


class SetupFailed(Exception):
    """A step failed. The message is plain text for the host."""


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SetupFailed(f"{name} is not set.")
    return value


def _wait_for_stalwart(st: Stalwart, method: str, seconds: int = 120) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            st.call([[method, {"ids": ["singleton"]}, "0"]])
            return
        except StalwartError as exc:
            if exc.type not in ("connection", "http") or time.monotonic() > deadline:
                raise SetupFailed(
                    f"The mail server did not answer at {STALWART_URL} ({exc.type})."
                ) from exc
            time.sleep(2)


# ---- bootstrap -----------------------------------------------------------


def _find_login(value) -> tuple[str, str] | None:
    """Find the permanent admin sign-in (username and secret) in the reply."""
    if isinstance(value, dict):
        if isinstance(value.get("username"), str) and isinstance(
            value.get("secret"), str
        ):
            return value["username"], value["secret"]
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            found = _find_login(item)
            if found:
                return found
    return None


def _env_line(name: str, value: str) -> str:
    # Single quotes keep the value literal for Docker Compose env files.
    if "'" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{name} holds a character an env file cannot keep")
    return f"{name}='{value}'\n"


def bootstrap() -> None:
    hostname = _env("MOC_HOSTNAME")
    domain = _env("MOC_DEFAULT_DOMAIN")
    st = Stalwart(
        STALWART_URL, _env("MOC_BOOTSTRAP_USER"), _env("MOC_BOOTSTRAP_PASSWORD")
    )
    _wait_for_stalwart(st, "x:Bootstrap/get")
    responses = st.call(
        [
            [
                "x:Bootstrap/set",
                {
                    "update": {
                        "singleton": {
                            "defaultHostname": hostname,
                            "defaultDomain": domain,
                            # The first certificate order waits for the
                            # certificate step, once Caddy forwards port 80.
                            "requestTlsCertificate": False,
                            "generateDkimKeys": False,
                        }
                    }
                },
                "0",
            ]
        ]
    )
    result = responses[0][1]
    for err in (result.get("notUpdated") or {}).values():
        raise SetupFailed(
            "The mail server refused first-run setup: "
            f"{err.get('type', 'error')} {err.get('description', '')}".strip()
        )
    login = _find_login(result)
    if not login:
        raise SetupFailed("The mail server's first-run reply held no admin sign-in.")
    user, secret = login

    # The reply is shown once only. Save it before anything else.
    try:
        lines = _env_line("STALWART_ADMIN_USER", user) + _env_line(
            "STALWART_ADMIN_SECRET", secret
        )
        with open(SECRETS_FILE, "a", encoding="utf-8") as f:
            f.write(lines)
            f.flush()
            os.fsync(f.fileno())
    except (OSError, ValueError) as exc:
        raise SetupFailed(
            "The admin sign-in could not be saved. Nothing has been received yet;"
            " start again from nothing."
        ) from exc
    print(f"Mail server set up for {domain}. Admin sign-in saved.")


# ---- configure -----------------------------------------------------------


def _admin() -> Stalwart:
    return Stalwart(
        STALWART_URL, _env("STALWART_ADMIN_USER"), _env("STALWART_ADMIN_SECRET")
    )


def _singleton(st: Stalwart, obj: str) -> dict:
    rows = st._get(f"x:{obj}/get", ["singleton"])
    return rows[0] if rows else {}


def _update_singleton(st: Stalwart, obj: str, wanted: dict) -> bool:
    """Set fields on a singleton object. Returns True if anything changed."""
    current = _singleton(st, obj)
    changes = {k: v for k, v in wanted.items() if current.get(k) != v}
    if changes:
        st._set(f"x:{obj}/set", {"update": {"singleton": changes}})
    return bool(changes)


def _configure_provider(st: Stalwart, hostname: str, domain: str) -> str | None:
    """Make sure a Let's Encrypt provider using HTTP-01 exists. Returns its id.

    Creating or changing the provider starts no certificate order.
    """
    providers = st._get("x:AcmeProvider/get", None)
    if not providers:
        try:
            created = st._set(
                "x:AcmeProvider/set",
                {
                    "create": {
                        "a": {
                            "description": "Let's Encrypt",
                            "challengeType": "Http01",
                            "contact": {f"postmaster@{domain}": True},
                        }
                    }
                },
            )
        except StalwartError as exc:
            print(
                f"Warning: no certificate provider, so no certificate for {hostname}"
                f" ({exc.type}: {exc.description}).",
                file=sys.stderr,
            )
            return None
        providers = [{"id": created["created"]["a"]["id"], "challengeType": "Http01"}]
        print("Certificate provider added.")
    for p in providers:
        if p.get("challengeType") != "Http01":
            st._set(
                "x:AcmeProvider/set",
                {"update": {p["id"]: {"challengeType": "Http01"}}},
            )
            print("Certificate check set to use port 80.")
    return providers[0]["id"]


def certificate() -> None:
    """Point the default domain's certificate at the mail hostname only.

    Saving the domain starts a certificate order (HTTP-01 on port 80), so
    mocmail runs this only after Caddy forwards the challenge path to
    Stalwart, and it saves nothing when the setting is already in place.
    """
    hostname = _env("MOC_HOSTNAME")
    domain = _env("MOC_DEFAULT_DOMAIN")
    st = _admin()
    _wait_for_stalwart(st, "x:SystemSettings/get")
    provider_id = _configure_provider(st, hostname, domain)
    if not provider_id:
        return
    found = st.domain_by_name(domain)
    if not found:
        raise SetupFailed(f"The mail server has no domain {domain}.")
    label = hostname.split(".", 1)[0]
    wanted = {
        "@type": "Automatic",
        "acmeProviderId": provider_id,
        "subjectAlternativeNames": {label: True},
    }
    current = st._get("x:Domain/get", [found.id])[0].get("certificateManagement")
    current = current or {}
    if any(current.get(k) != v for k, v in wanted.items()):
        # Saving the domain asks for a new certificate, so only save a change.
        st._set(
            "x:Domain/set",
            {"update": {found.id: {"certificateManagement": wanted}}},
        )
        print(f"Certificate requested for {hostname}.")
    else:
        print(f"Certificate for {hostname} already requested.")


def _configure_from_header(st: Stalwart) -> None:
    with open(SIEVE_FILE, encoding="utf-8") as f:
        contents = f.read()
    scripts = [
        s
        for s in st._get("x:SieveSystemScript/get", None)
        if (s.get("name") or "").lower() == SCRIPT_NAME
    ]
    if not scripts:
        st._set(
            "x:SieveSystemScript/set",
            {
                "create": {
                    "s": {"name": SCRIPT_NAME, "isActive": True, "contents": contents}
                }
            },
        )
        print("From line check added.")
    else:
        s = scripts[0]
        changes = {}
        # Stalwart stores the text without its final newline.
        if (s.get("contents") or "").strip() != contents.strip():
            changes["contents"] = contents
        if not s.get("isActive"):
            changes["isActive"] = True
        if changes:
            st._set("x:SieveSystemScript/set", {"update": {s["id"]: changes}})
            print("From line check updated.")
    if _update_singleton(
        st, "MtaStageData", {"script": {"match": {}, "else": f"'{SCRIPT_NAME}'"}}
    ):
        print("From line check switched on.")


def _configure_postmaster(st: Stalwart, domain: str) -> None:
    password = _env("MOC_POSTMASTER_SECRET")
    domains = st.domains()
    default = next((d for d in domains if d.name.lower() == domain.lower()), None)
    if not default:
        raise SetupFailed(f"The mail server has no domain {domain}.")
    rows = [
        r
        for r in st._get("x:Account/get", None)
        if r.get("@type") == "User"
        and r.get("name") == "postmaster"
        and r.get("domainId") == default.id
    ]
    if rows:
        person_id = rows[0]["id"]
    else:
        person_id = st.create_person("postmaster", default.id, "Postmaster")
        print(f"Account postmaster@{domain} created.")
    st.set_password(person_id, password)
    st.set_addresses(
        person_id, [("postmaster", d.id) for d in domains if d.id != default.id]
    )


def configure() -> None:
    hostname = _env("MOC_HOSTNAME")
    domain = _env("MOC_DEFAULT_DOMAIN")
    st = _admin()
    _wait_for_stalwart(st, "x:SystemSettings/get")

    _configure_provider(st, hostname, domain)
    _configure_from_header(st)

    # Caddy is the only proxy and the HTTP listeners are reachable only on the
    # Compose network, so the last X-Forwarded-For entry is the real client.
    if _update_singleton(
        st, "Http", {"clientIpSource": "xForwardedFor", "forwardedHops": 1}
    ):
        print("Mail server reads the client address from the web server.")

    # People's own filters may not forward mail. Vacation replies still work.
    if _update_singleton(st, "SieveUserInterpreter", {"maxRedirects": 0}):
        print("Forwarding from personal filters switched off.")

    _configure_ban(st)
    _configure_front_allowed(st)
    _configure_postmaster(st, domain)
    print("Mail server settings are in place.")


BAN_PERIOD_MS = 60 * 60 * 1000
BAN_MIN_FAILURES = 10


def _configure_ban(st: Stalwart) -> None:
    """Make a block for wrong passwords end after an hour.

    A family shares one home address, so a permanent block (Stalwart's
    default) would shut everyone out of mail until the host removed it.
    The number of failures before a block is raised to at least 10.
    """
    current = _singleton(st, "Security")
    wanted: dict = {"authBanPeriod": BAN_PERIOD_MS}
    rate = current.get("authBanRate") or {}
    if not isinstance(rate.get("count"), int) or rate["count"] < BAN_MIN_FAILURES:
        wanted["authBanRate"] = {
            "count": BAN_MIN_FAILURES,
            "period": rate.get("period") or 86_400_000,
        }
    if _update_singleton(st, "Security", wanted):
        # Checked on Stalwart v1: new blocks get no end time until the
        # settings are read again.
        st.reload()
        print("Blocks after wrong passwords now end after an hour.")


# Fixed addresses (compose.yaml) of the two containers that check passwords for
# other people. Stalwart never blocks them. The front limits wrong passwords per
# client address itself; webmail asks the front to count every sign-in per
# client address (the moc_limit plugin), and Roundcube also limits per account.
FRONT_ADDRESS = "10.213.71.3"
ROUNDCUBE_ADDRESS = "10.213.71.4"
NEVER_BLOCKED = {
    FRONT_ADDRESS: "Means of Correspondence front; it limits wrong passwords itself",
    ROUNDCUBE_ADDRESS: "Webmail; the front limits its sign-ins per client address",
}


def _configure_front_allowed(st: Stalwart) -> None:
    """Keep Stalwart from blocking the front's and webmail's fixed addresses.

    Every sign-in check the front or webmail makes on a person's behalf
    reaches Stalwart from one address, so a block on it would lock every
    person out of their page or webmail.
    """
    have = {
        (row.get("address") or "").split("/")[0]
        for row in st._get("x:AllowedIp/get", None)
    }
    create = {
        f"a{i}": {"address": address, "reason": reason}
        for i, (address, reason) in enumerate(NEVER_BLOCKED.items())
        if address not in have
    }
    if not create:
        return
    st._set("x:AllowedIp/set", {"create": create})
    # The allowed list applies after the settings are read again.
    st.reload()
    print("The front's and webmail's addresses are never blocked.")


# ---- setup code ----------------------------------------------------------


def hash_setup_code(code: str, salt: bytes) -> str:
    """scrypt of the code's words, lowercased and joined by single spaces."""
    normal = " ".join(code.lower().replace("-", " ").split())
    digest = hashlib.scrypt(normal.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def setup_code() -> None:
    store = Store(_env("MOC_DB"))
    code = " ".join(secrets.choice(WORDS) for _ in range(SETUP_CODE_WORDS))
    store.set(SETUP_CODE_KEY, hash_setup_code(code, secrets.token_bytes(16)))
    print(code)


def reset_host_password() -> None:
    """Delete the host password and print a new setup code.

    Every host session ends, because a host session is tied to the stored
    password. /setup asks for the code again.
    """
    store = Store(_env("MOC_DB"))
    code = " ".join(secrets.choice(WORDS) for _ in range(SETUP_CODE_WORDS))
    store.reset_host(
        HOST_PASSWORD_KEY, SETUP_CODE_KEY, hash_setup_code(code, secrets.token_bytes(16))
    )
    print(code)


def counts() -> None:
    """Print "<people> <domains>". People are those the host manages (the
    people page's list), so a fresh install reports 0."""
    st = _admin()
    _wait_for_stalwart(st, "x:SystemSettings/get")
    people = [p for p in st.people() if not is_hidden(p)]
    print(f"{len(people)} {len(st.domains())}")


COMMANDS = {
    "bootstrap": bootstrap,
    "configure": configure,
    "certificate": certificate,
    "setup-code": setup_code,
    "counts": counts,
    "reset-host-password": reset_host_password,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(f"Usage: python -m moc_front.provision {'|'.join(COMMANDS)}", file=sys.stderr)
        return 2
    try:
        COMMANDS[argv[0]]()
    except SetupFailed as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except StalwartError as exc:
        print(f"The mail server refused a setting: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
