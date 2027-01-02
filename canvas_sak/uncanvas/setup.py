"""help-me-setup for uncanvas-sak"""

import configparser
import secrets
import sys
from typing import Callable, NamedTuple

import click

from canvas_sak.core import error, info, output, warn
from canvas_sak.uncanvas import google, oauth_client
from canvas_sak.uncanvas.google import Google, GoogleError


class Test(NamedTuple):
    __test__ = False  # not one of pytest's
    name: str
    service: str  # the key of google.SCOPES
    run: Callable  # called with a Google, a unique name, and a list to add (what, how to delete it) to
    advice: str  # what it means when it doesn't work
    required: bool = False

    @property
    def makes_something(self):
        return self.service not in ("gmail", "uploads")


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


def is_uncertain(client, e):
    """Return whether Google might have done what was asked, although there was an error or ctrl-c"""
    return client.is_changing if isinstance(e, KeyboardInterrupt) else e.uncertain


def try_group(client, name, cleanup):
    address = f"{name}@{client.email.partition('@')[2]}"
    customer = client.customer()
    group = None
    # before making it, because that can take a while, and it can still appear after an interruption
    cleanup.append((f"group {address}", lambda: client.delete_group(address, group)))
    try:
        group = client.create_group(address, name, customer)
    except (GoogleError, KeyboardInterrupt) as e:
        if not is_uncertain(client, e):
            cleanup.pop()
        raise


TESTS = [
    Test("form", "files", try_form, "there can't be quizzes", required=True),
    Test("sheet", "files", try_sheet, "there can't be grades", required=True),
    Test("calendar", "calendar", create_calendar, "there can't be a course calendar", required=True),
    Test("public calendar", "calendar sharing", try_public_calendar,
         "you have to share the calendar with the students yourself"),
    Test("group", "groups", try_group, "you have to make the group by hand at https://groups.google.com"),
    Test("gmail", "gmail", lambda client, name, cleanup: client.check_gmail(),
         "discussions, message-students, and archive-inbox can't work, and students don't get announcements as a mail"),
    Test("uploads", "uploads", lambda client, name, cleanup: client.check_uploads(),
         "students can only hand in links and text, and no files"),
]

REQUIRED = ["files", "calendar"]

# what the other services allow, which is more than uncanvas-sak needs, and what they are for
OPTIONAL = {
    "calendar sharing": ("see and change who has access to every calendar that you own",
                         "show the course calendar to the students"),
    "groups": ("see, change, create, and delete every group that you can access, and its members",
               "make the group for the discussions and announcements"),
    "gmail": ("read, write, and send all of your mail",
              "read the discussions, send messages and announcements to students, and archive your inbox"),
    "uploads": ("see and download every file in your Google Drive", "download the files that students hand in"),
}


def get_client():
    """Return the file of the OAuth client, and whether it is a new one"""
    try:
        try:
            return oauth_client.configured_client(), False
        except ValueError as e:
            error(e)
        oauth_client.get_client()
        return oauth_client.configured_client(), True
    except configparser.Error as e:
        error(f"there was a problem reading {google.config_ini}: {e}")
    except OSError as e:
        error(f"could not save the client: {e}")
    except ValueError as e:
        error(e)
    sys.exit(2)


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
    info("if the browser says that the access is blocked, press ctrl-c here to continue. if it also says "
         "client_user_mismatch or org_internal, it is not the account that you made the client with")

    def attempt(services):
        """Return a Google and the services that the user allowed, or None if the login fails"""
        info(f"log in with your school account in the browser, for {', '.join(services)}")
        try:
            session = google.login(oauth_client.read_client(path), services)
        except GoogleError as e:
            error(f"the login failed: {e}")
            return None
        granted = google.granted(session, services)
        missing = [service for service in REQUIRED if service not in granted]
        if missing:
            error(f"the login does not include {', '.join(missing)}, which uncanvas-sak needs. "
                  "run this again, and leave everything checked in the browser")
            sys.exit(2)
        try:
            google.save_login(session)
        except OSError as e:
            error(f"could not save the login: {e}")
            sys.exit(2)
        return Google(session), granted

    result = attempt(wanted)
    if result:
        return result
    if wanted == REQUIRED:
        sys.exit(2)
    # it fails completely if the school blocks one of the services, and Google doesn't tell which
    info("your school might block some of it. adding the services one by one, to find out which")
    result = attempt(REQUIRED)
    if not result:
        sys.exit(2)
    for service in wanted[len(REQUIRED):]:
        result = attempt(result[1] + [service]) or result
    return result


def run_tests(client, services, tests=TESTS, last=False):
    """Return whether everything that is required works, and the tests whose API is not turned on. the
    last time, they are like the others that don't work"""
    name = f"uncanvas-sak-test-{secrets.token_hex(4)}"
    cleanup = []
    usable = True
    off = []
    try:
        for test in tests:
            registered = len(cleanup)
            try:
                if test.service not in services:
                    raise GoogleError("the login does not include it")
                client.is_changing = False  # what the test before it did is known
                test.run(client, name, cleanup)
                output(f"{test.name}: works")
            except (GoogleError, KeyboardInterrupt) as e:
                interrupted = isinstance(e, KeyboardInterrupt)
                if not interrupted and e.disabled and not last:
                    output(f"{test.name}: its API is not turned on")
                    off.append(test)
                    continue
                if not interrupted:
                    output(f"{test.name}: does not work: {e}")
                    warn(f"    without it {test.advice}")
                if is_uncertain(client, e) and len(cleanup) == registered and test.makes_something:
                    error(f"Google might have made the test {test.name} anyway. look for {name}, and delete it")
                if interrupted:
                    raise
                usable = usable and not test.required
    finally:
        client.patience = 0  # what was made has an API that is on
        interrupted = False
        for what, delete in reversed(cleanup):
            try:
                delete()
            except (Exception, KeyboardInterrupt) as e:  # whatever it is, the others still have to be deleted
                interrupted = interrupted or isinstance(e, KeyboardInterrupt)
                error(f"could not delete the test {what} ({name}): {e or 'interrupted'}. "
                      "please check if it is there, and delete it")
        if interrupted:
            raise KeyboardInterrupt
    return usable, off


def check_github():
    """Exits if GitHub can't be used"""
    from canvas_sak.uncanvas import repo
    try:
        info(f"you are logged in to GitHub as {repo.call('GET', '/user')['login']}")
        problem = repo.missing_scopes()
    except repo.CourseError as e:
        problem = e.message
    if problem:
        error(problem)
        sys.exit(2)


def check_setup():
    """Check GitHub, log in to Google, and try everything that uncanvas-sak needs. exits with 0 if it is usable"""
    check_github()
    try:
        google.libraries()
    except GoogleError as e:
        error(e)
        sys.exit(2)
    path, new = get_client()
    if new:
        oauth_client.enable_apis(path)
    client, services = log_in(path)
    client.patience = google.API_WAIT if new else 0

    def enable_apis():
        oauth_client.enable_apis(path)
        client.patience = google.API_WAIT

    try:
        client.email
    except GoogleError as e:
        if e.disabled:
            enable_apis()
    try:
        info(f"you are logged in to Google as {client.email}")
    except GoogleError as e:
        error(f"problem accessing Google: {e}")
        sys.exit(2)
    made = ", ".join(test.name for test in TESTS if test.service in services and test.makes_something)
    if not click.confirm(f"your school decides what you can do. to find out, is it ok to make these for a test, "
                         f"and delete them again: {made}?"):
        sys.exit(2)
    usable, off = run_tests(client, services)
    if off:
        enable_apis()
        usable = run_tests(client, services, off, last=True)[0] and usable
    sys.exit(0 if usable else 2)
