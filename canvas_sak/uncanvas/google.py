"""Access to Google for uncanvas-sak"""

import json
import os
import time
from configparser import ConfigParser
from urllib.parse import quote

import click

from canvas_sak.core import config_ini, info

TOKEN_FILE = click.get_app_dir("uncanvas_sak_google.json")

_SCOPE = "https://www.googleapis.com/auth/"
# what to ask for, for each kind of service. these are the narrowest that work, but only the
# first two are limited to what uncanvas-sak made. the others include everything that the user
# has, so they are optional, and help-me-setup says what they allow
SCOPES = {
    "files": [_SCOPE + "drive.file"],  # forms and sheets too
    "calendar": [_SCOPE + "calendar.app.created"],
    "calendar sharing": [_SCOPE + "calendar.acls"],
    "groups": [_SCOPE + "cloud-identity.groups"],
    "gmail": [_SCOPE + "gmail.modify"],
}

DRIVE = "https://www.googleapis.com/drive/v3"
FORMS = "https://forms.googleapis.com/v1/forms"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
CALENDARS = "https://www.googleapis.com/calendar/v3/calendars"
IDENTITY = "https://cloudidentity.googleapis.com/v1"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"

GROUP_LABEL = "cloudidentity.googleapis.com/groups.discussion_forum"


# how long to wait for something that Google is still working on, and between looking, in seconds
WAIT = 60
POLL = 3
# the same for an API that was just turned on
API_WAIT = 300
API_POLL = 10


class GoogleError(Exception):
    """uncertain is whether it might have worked anyway, and disabled whether the API is not turned on"""

    def __init__(self, message, uncertain=False, status=None, disabled=False):
        super().__init__(message)
        self.uncertain = uncertain
        self.status = status
        self.disabled = disabled


def config():
    parser = ConfigParser()
    parser.read([config_ini])
    return parser


def google_config():
    parser = config()
    return parser["GOOGLE"] if "GOOGLE" in parser else {}


def write_private(path, text):
    """Write a file that only the user can read, from the moment that it exists"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fd:
        os.chmod(path, 0o600)  # it can be there already
        fd.write(text)


def login(client_file, services):
    """Ask the user to log in with the browser, and remember it"""
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        raise GoogleError("the google libraries are missing. install them with: pip install 'canvas-sak[uncanvas]'")
    # the user can leave out some of the scopes, which is not an error
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    try:
        flow = InstalledAppFlow.from_client_secrets_file(client_file, [s for name in services for s in SCOPES[name]])
        # without consent Google only gives a refresh token to the first login, and it is needed after an hour
        credentials = flow.run_local_server(port=0, timeout_seconds=300, prompt="consent")
    except KeyboardInterrupt:
        # when something is blocked Google says so in the browser, and there is no answer to wait for
        raise GoogleError("stopped")
    except Exception as e:
        raise GoogleError(str(e) or type(e).__name__)
    save_login(credentials)
    return saved_login()


def save_login(credentials):
    content = json.loads(credentials.to_json())
    if not content.get("refresh_token"):
        raise GoogleError("Google did not give a refresh token, so the login can't be remembered")
    content["scopes"] = list(credentials.granted_scopes or content["scopes"])
    write_private(TOKEN_FILE, json.dumps(content))


def saved_login():
    """Return the session of the last login, or None if there isn't one"""
    if not os.path.exists(TOKEN_FILE):
        return None
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials
    except ImportError:
        raise GoogleError("the google libraries are missing. install them with: pip install 'canvas-sak[uncanvas]'")
    try:
        return AuthorizedSession(Credentials.from_authorized_user_file(TOKEN_FILE))
    except ValueError as e:
        raise GoogleError(f"{TOKEN_FILE} is not usable: {e}")


def granted(session, services):
    """Return which of the services the login includes. the user can leave out some of them in the browser"""
    scopes = set(session.credentials.scopes)
    return [name for name in services if scopes.issuperset(SCOPES[name])]


class Google:
    """The things that uncanvas-sak needs from Google. session is a requests session that is logged in"""

    def __init__(self, session):
        self.session = session
        self.patience = 0  # how many seconds are left to wait for APIs that were just turned on
        self._email = None

    def request(self, method, url, body, params):
        """Return the response, and whether the API is not turned on"""
        try:
            response = self.session.request(method, url, json=body, params=params, timeout=60)
        except Exception as e:  # the network, or a login that has expired
            raise GoogleError(str(e), uncertain=method != "GET")
        # the older APIs have another name for it
        return response, response.status_code == 403 and any(
            reason in response.text for reason in ("SERVICE_DISABLED", "accessNotConfigured"))

    def call(self, method, url, body=None, result=None, **params):
        """Return the content of the response, or only its result, if that is given"""
        response, disabled = self.request(method, url, body, params)
        while disabled and self.patience > 0:
            if self.patience == API_WAIT:
                info("Google is still turning on the APIs. that can take a few minutes")
            self.patience -= API_POLL
            time.sleep(API_POLL)
            response, disabled = self.request(method, url, body, params)
        if response.status_code >= 400:
            try:
                message = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = response.text[:200]
            raise GoogleError(message or f"error {response.status_code}", status=response.status_code, disabled=disabled,
                              uncertain=method != "GET" and response.status_code >= 500)
        try:
            content = response.json() if response.content else {}
        except ValueError:
            content = None
        if not isinstance(content, dict) or result and result not in content:
            raise GoogleError(f"unexpected answer from Google: {response.text[:200]}", uncertain=method != "GET")
        return content[result] if result else content

    @property
    def email(self):
        if not self._email:
            self._email = self.call("GET", f"{DRIVE}/about", result="user", fields="user")["emailAddress"]
        return self._email

    def delete_file(self, id):
        self.call("DELETE", f"{DRIVE}/files/{quote(id, safe='')}")

    def create_form(self, title):
        return self.call("POST", FORMS, {"info": {"title": title}}, result="formId")

    def make_quiz(self, form_id):
        """Turn a form into a quiz that knows who answered it, and open it"""
        self.call("POST", f"{FORMS}/{form_id}:batchUpdate", {"requests": [{"updateSettings": {
            "settings": {"quizSettings": {"isQuiz": True}, "emailCollectionType": "VERIFIED"},
            "updateMask": "quizSettings.isQuiz,emailCollectionType"}}]})
        self.call("POST", f"{FORMS}/{form_id}:setPublishSettings", {
            "publishSettings": {"publishState": {"isPublished": True, "isAcceptingResponses": True}}})

    def create_sheet(self, title):
        return self.call("POST", SHEETS, {"properties": {"title": title}}, result="spreadsheetId")

    def create_calendar(self, name):
        return self.call("POST", CALENDARS, {"summary": name}, result="id")

    def publish_calendar(self, id):
        self.call("POST", f"{CALENDARS}/{quote(id, safe='')}/acl", {"role": "reader", "scope": {"type": "default"}})

    def delete_calendar(self, id):
        self.call("DELETE", f"{CALENDARS}/{quote(id, safe='')}")

    def customer(self):
        """Return the id that Google has for the school. only the groups that the user is in tell it"""
        if google_config().get("customer"):
            return "customers/" + google_config()["customer"].removeprefix("customers/")
        try:
            # the documentation says that the query needs a label too, but Google doesn't take it with one
            found = self.call("GET", f"{IDENTITY}/groups/-/memberships:searchDirectGroups", pageSize=1000,
                              query=f"member_key_id == '{self.email}'").get("memberships", [])
        except GoogleError as e:
            if not e.disabled:  # that says enough
                e.args = (f"looking up the id of your school: {e}",)
            raise
        school = self.email.partition("@")[2].lower()

        def distance(membership):
            """the user can be in groups of other schools too, which have another customer id"""
            domain = membership.get("groupKey", {}).get("id", "").partition("@")[2].lower()
            return 0 if domain == school else 1 if domain.endswith("." + school) or school.endswith("." + domain) else 2

        for membership in sorted((m for m in found if distance(m) < 2), key=distance)[:50]:
            try:
                parent = self.call("GET", f"{IDENTITY}/{membership['group']}", result="parent")
            except GoogleError:
                continue  # not every group lets its members see this
            if parent.startswith("customers/"):
                return parent
        raise GoogleError("you are not in a group that tells the customer id of your school. "
                          "if you know the id, add customer=C... to [GOOGLE]")

    def find_group(self, address):
        return self.call("GET", f"{IDENTITY}/groups:lookup", result="name", **{"groupKey.id": address})

    def finish(self, operation, what, is_done):
        """Return the response of an operation on a group, which can be an error, or not be there yet.

        an operation that isn't done can't be asked for, so is_done looks at the group. it returns None
        as long as the operation has no effect"""
        if operation.get("error"):
            raise GoogleError(operation["error"].get("message") or f"{what} failed")
        if operation.get("done"):
            return operation.get("response", {})
        for _ in range(WAIT // POLL):
            time.sleep(POLL)
            result = is_done()
            if result is not None:
                return result
        raise GoogleError(f"{what} was not finished after {WAIT} seconds", uncertain=True)

    def create_group(self, address, name):
        """Returns the resource name of the group, or None if Google didn't say it"""
        def is_there():
            try:
                return {"name": self.find_group(address)}
            except GoogleError:
                return None

        operation = self.call("POST", f"{IDENTITY}/groups", {
            "parent": self.customer(), "groupKey": {"id": address}, "displayName": name, "labels": {GROUP_LABEL: ""}},
            initialGroupConfig="WITH_INITIAL_OWNER")
        return self.finish(operation, f"making the group {address}", is_there).get("name")

    def delete_group(self, address, name=None):
        """name is the resource name, if it is known"""
        def is_gone():
            try:
                self.find_group(address)
            except GoogleError as e:
                # Google answers 403 for a group that isn't there. it isn't one that the user may not see, because they
                # could delete it. any other error doesn't say that it is gone
                return {} if e.status in (403, 404) else None

        operation = self.call("DELETE", f"{IDENTITY}/{name or self.find_group(address)}")
        self.finish(operation, f"deleting the group {address}", is_gone)

    def check_gmail(self):
        self.call("GET", f"{GMAIL}/profile")
