"""Live sessions, disposable people, and credential-safe failure reports."""

import os
import sys
from contextlib import ExitStack
from pathlib import Path

import pytest

from live import (
    DOMAIN, PEOPLE, Person, accept, browser, find_person, invitation,
    remove_person, submit, unique,
)


def pytest_sessionstart(session):
    if sys.platform != "linux" or not all(os.environ.get(name) for name in (
        "MOC_HOST", "MOC_HOST_PASSWORD", "MOC_T8A_PASSWORD", "MOC_T8B_PASSWORD"
    )):
        raise pytest.UsageError("Use sudo tests/run.sh on the mail server.")


def pytest_collection_modifyitems(items):
    # The attack tests leave this server unable to sign in to /setup, /me and
    # webmail for 15 minutes, so they run after everything else, in file order.
    items.sort(key=lambda item: item.path.name == "test_attacks.py")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.failed and call.excinfo:
        error = call.excinfo
        frame = next((entry for entry in reversed(error.traceback)
                      if Path(entry.path).parent == item.path.parent), error.traceback[-1])
        # Only our explicit assertion messages are safe. Protocol exceptions
        # can include credentials, full request URLs, or mailbox contents.
        reason = error.typename
        if error.type is AssertionError and Path(error.traceback[-1].path).parent == item.path.parent:
            reason += ": " + str(error.value)
        report.longrepr = f"{Path(frame.path).name}:{frame.lineno + 1} {reason}"
    return report


@pytest.fixture(scope="session")
def host():
    with browser() as client:
        submit(client, "/setup", "/setup/login", password=os.environ["MOC_HOST_PASSWORD"])
        assert client.get(PEOPLE).status_code == 200, "Host cannot open People"
        yield client


@pytest.fixture
def create(host):
    with ExitStack() as cleanup:
        def add(*, extras="", active=True):
            local = unique()
            person = Person(local + "@" + DOMAIN)
            assert find_person(host, person.address) is None, "Address in use"
            # Register before the write in case a response is lost.
            cleanup.callback(remove_person, host, person)
            reply = submit(host, PEOPLE, PEOPLE, 200, name=local, local=local,
                           domain=DOMAIN, extras=extras)
            person.path = find_person(host, person.address)
            assert person.path, "Added person missing"
            person.link = invitation(reply)
            if active:
                accept(person, person.link)
            return person

        yield add


@pytest.fixture
def client():
    with browser() as session:
        yield session
