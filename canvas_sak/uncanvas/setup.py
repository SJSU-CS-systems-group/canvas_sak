"""help-me-setup for uncanvas-sak"""

import json
import secrets
import sys
from typing import Callable, NamedTuple

import click

from canvas_sak.core import error, info, output, warn
from canvas_sak.uncanvas import google
from canvas_sak.uncanvas.google import Google, GoogleError

APIS = ("forms.googleapis.com,sheets.googleapis.com,drive.googleapis.com,calendar-json.googleapis.com,"
        "cloudidentity.googleapis.com,gmail.googleapis.com")

INSTRUCTIONS = """
uncanvas-sak needs an OAuth client to access Google as you. you have to do this once:

1. go to https://console.cloud.google.com with your school account and create a project
2. enable the APIs: https://console.cloud.google.com/flows/enableapi?apiid={apis}
3. in "Google Auth Platform", set up the app with the audience "Internal". with "External" you
   would have to log in again every 7 days
4. in "Clients", create a client of the type "Desktop app" and download its JSON file
5. add this to {config}:

[GOOGLE]
client=/path/to/the/file.json
"""


class Test(NamedTuple):
    __test__ = False  # not one of pytest's
    name: str
    service: str  # the key of google.SCOPES
    run: Callable  # called with a Google, a unique name, and a list to add (what, how to delete it) to
    advice: str  # what it means when it doesn't work
    required: bool = False


def try_form(client, name, cleanup):
    form = client.create_form(name)
    cleanup.append((f"form {form}", lambda: client.delete_file(form)))
    client.make_quiz(form)


def try_sheet(client, name, cleanup):
    sheet = client.create_sheet(name)
    cleanup.append((f"sheet {sheet}", lambda: client.delete_file(sheet)))


def create_calendar(client, name, cleanup):
    calendar = client.create_calendar(name)
    cleanup.append((f"calendar {calendar}", lambda: client.delete_calendar(calendar)))
    return calendar


def try_public_calendar(client, name, cleanup):
    client.publish_calendar(create_calendar(client, f"{name}-public", cleanup))


def try_group(client, name, cleanup):
    address = f"{name}@{client.email.partition('@')[2]}"
    group = None
    try:
        group = client.create_group(address, name)
    except GoogleError as e:
        if not e.uncertain:
            raise
        # it can still appear
        cleanup.append((f"group {address}", lambda: client.delete_group(address)))
        raise
    cleanup.append((f"group {address}", lambda: client.delete_group(address, group)))


TESTS = [
    Test("form", "files", try_form, "there can't be quizzes", required=True),
    Test("sheet", "files", try_sheet, "there can't be grades", required=True),
    Test("calendar", "calendar", create_calendar, "there can't be a course calendar", required=True),
    Test("public calendar", "calendar sharing", try_public_calendar,
         "you have to share the calendar with the students yourself"),
    Test("group", "groups", try_group, "you have to make the group by hand at https://groups.google.com"),
    Test("gmail", "gmail", lambda client, name, cleanup: client.check_gmail(),
         "discussions, message-students, and archive-inbox can't work"),
]

REQUIRED = ["files", "calendar"]

# what the other services allow, which is more than uncanvas-sak needs, and what they are for
OPTIONAL = {
    "calendar sharing": ("see and change who has access to every calendar that you own",
                         "show the course calendar to the students"),
    "groups": ("see, change, create, and delete every group that you can access, and its members",
               "make the group for the discussions"),
    "gmail": ("read, write, and send all of your mail", "read the discussions, send messages to students, and archive your inbox"),
}


def fail(message):
    error(message)
    info(INSTRUCTIONS.format(apis=APIS, config=google.config_ini))
    sys.exit(2)


def client_file():
    path = google.google_config().get("client")
    if not path:
        fail(f"there is no OAuth client in {google.config_ini}")
    try:
        with open(path) as fd:
            content = json.load(fd)
    except OSError as e:
        fail(f"can't read {path}: {e.strerror}")
    except ValueError:
        content = {}
    if "installed" not in content:
        fail(f"{path} is not the JSON file of a client of the type Desktop app")
    return path


def choose_services():
    """Say what the login allows, and return the services that the user agrees to"""
    info("uncanvas-sak needs access to the files and calendars that it makes itself. it can't see your other ones.\n"
         "the rest is optional. Google has no way to limit it to what uncanvas-sak uses:")
    services = list(REQUIRED)
    for service, (allows, purpose) in OPTIONAL.items():
        if click.confirm(f"{service}: this lets it {allows}. it is used to {purpose}. include it?", default=True):
            services.append(service)
    return services


def log_in(path):
    """Return a Google, and the services that the login includes"""
    wanted = choose_services()
    info("if the browser says that the access is blocked, press ctrl-c here to continue")

    def attempt(services):
        info(f"log in with your school account in the browser, for {', '.join(services)}")
        try:
            return Google(google.login(path, services))
        except GoogleError as e:
            error(f"the login failed: {e}")
            return None

    client = attempt(wanted)
    if client:
        return client, wanted
    if wanted == REQUIRED:
        sys.exit(2)
    # it fails completely if the school blocks one of the services, and Google doesn't tell which
    info("your school might block some of it. adding the services one by one, to find out which")
    services = REQUIRED
    client = attempt(services)
    if not client:
        sys.exit(2)
    for service in wanted[len(REQUIRED):]:
        added = attempt(services + [service])
        if added:
            client, services = added, services + [service]
    return client, services


def run_tests(client, services):
    """Return whether everything that is required works"""
    name = f"uncanvas-sak-test-{secrets.token_hex(4)}"
    cleanup = []
    usable = True
    try:
        for test in TESTS:
            registered = len(cleanup)
            try:
                if test.service not in services:
                    raise GoogleError("the login does not include it")
                test.run(client, name, cleanup)
                output(f"{test.name}: works")
            except GoogleError as e:
                output(f"{test.name}: does not work: {e}")
                warn(f"    without it {test.advice}")
                if e.uncertain and len(cleanup) == registered:
                    error(f"    Google might have made it anyway. look for {name}, and delete it")
                usable = usable and not test.required
    finally:
        for what, delete in reversed(cleanup):
            try:
                delete()
            except GoogleError as e:
                error(f"could not delete the test {what} ({name}): {e}. please check if it is there, and delete it")
    return usable


def check_setup():
    """Log in to Google, and try everything that uncanvas-sak needs. exits with 0 if it is usable"""
    client, services = log_in(client_file())
    try:
        info(f"you are logged in to Google as {client.email}")
    except GoogleError as e:
        error(f"problem accessing Google: {e}")
        sys.exit(2)
    made = ", ".join(test.name for test in TESTS if test.service in services and test.service != "gmail")
    if not click.confirm(f"your school decides what you can do. to find out, is it ok to make these for a test, "
                         f"and delete them again: {made}?"):
        sys.exit(2)
    sys.exit(0 if run_tests(client, services) else 2)
