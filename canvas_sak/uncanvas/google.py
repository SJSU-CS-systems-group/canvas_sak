"""Access to Google for uncanvas-sak"""

import json
import os
from configparser import ConfigParser
from urllib.parse import quote

import click

from canvas_sak.core import config_ini

TOKEN_FILE = click.get_app_dir("uncanvas_sak_google.json")

_SCOPE = "https://www.googleapis.com/auth/"
# what to ask for, for each kind of service. these are the narrowest that work: with
# drive.file and calendar.app.created only the files and calendars that uncanvas-sak made
# are accessible. gmail doesn't have anything like that
SCOPES = {
    "files": [_SCOPE + "drive.file"],  # forms and sheets too
    "calendar": [_SCOPE + "calendar.app.created", _SCOPE + "calendar.acls"],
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


class GoogleError(Exception):
    pass


def google_config():
    parser = ConfigParser()
    parser.read([config_ini])
    return parser["GOOGLE"] if "GOOGLE" in parser else {}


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
        credentials = flow.run_local_server(port=0, timeout_seconds=300)
    except Exception as e:
        raise GoogleError(str(e) or type(e).__name__)
    save_login(credentials)
    return saved_login()


def save_login(credentials):
    content = json.loads(credentials.to_json())
    content["scopes"] = list(credentials.granted_scopes or content["scopes"])
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    # only the user can read it, from the moment that it exists
    with open(os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fd:
        json.dump(content, fd)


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


class Google:
    """The things that uncanvas-sak needs from Google. session is a requests session that is logged in"""

    def __init__(self, session):
        self.session = session
        self._email = None

    def call(self, method, url, body=None, **params):
        try:
            response = self.session.request(method, url, json=body, params=params, timeout=60)
        except Exception as e:  # the network, or a login that has expired
            raise GoogleError(str(e))
        if response.status_code >= 400:
            try:
                message = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = response.text[:200]
            raise GoogleError(message or f"error {response.status_code}")
        return response.json() if response.content else {}

    @property
    def email(self):
        if not self._email:
            self._email = self.call("GET", f"{DRIVE}/about", fields="user")["user"]["emailAddress"]
        return self._email

    def delete_file(self, id):
        self.call("DELETE", f"{DRIVE}/files/{quote(id, safe='')}")

    def create_form(self, title):
        return self.call("POST", FORMS, {"info": {"title": title}})["formId"]

    def make_quiz(self, form_id):
        """Turn a form into a quiz that knows who answered it, and open it"""
        self.call("POST", f"{FORMS}/{form_id}:batchUpdate", {"requests": [{"updateSettings": {
            "settings": {"quizSettings": {"isQuiz": True}, "emailCollectionType": "VERIFIED"},
            "updateMask": "quizSettings.isQuiz,emailCollectionType"}}]})
        self.call("POST", f"{FORMS}/{form_id}:setPublishSettings", {
            "publishSettings": {"publishState": {"isPublished": True, "isAcceptingResponses": True}}})

    def create_sheet(self, title):
        return self.call("POST", SHEETS, {"properties": {"title": title}})["spreadsheetId"]

    def create_calendar(self, name):
        return self.call("POST", CALENDARS, {"summary": name})["id"]

    def publish_calendar(self, id):
        self.call("POST", f"{CALENDARS}/{quote(id, safe='')}/acl", {"role": "reader", "scope": {"type": "default"}})

    def delete_calendar(self, id):
        self.call("DELETE", f"{CALENDARS}/{quote(id, safe='')}")

    def customer(self):
        """Return the id that Google has for the school. only the groups that the user is in tell it"""
        if google_config().get("customer"):
            return f"customers/{google_config()['customer']}"
        found = self.call("GET", f"{IDENTITY}/groups/-/memberships:searchDirectGroups", pageSize=50,
                          query=f"member_key_id == '{self.email}' && '{GROUP_LABEL}' in labels").get("memberships", [])
        for membership in found:
            try:
                parent = self.call("GET", f"{IDENTITY}/{membership['group']}")["parent"]
            except GoogleError:
                continue  # not every group lets its members see this
            if parent.startswith("customers/"):
                return parent
        raise GoogleError("you are not in a group that tells the customer id of your school. "
                          "if you know the id, add customer=C... to [GOOGLE]")

    def create_group(self, address, name):
        operation = self.call("POST", f"{IDENTITY}/groups", {
            "parent": self.customer(), "groupKey": {"id": address}, "displayName": name, "labels": {GROUP_LABEL: ""}},
            initialGroupConfig="WITH_INITIAL_OWNER")
        if operation.get("error"):
            raise GoogleError(operation["error"].get("message", "the group could not be created"))
        if "response" in operation:
            return operation["response"]["name"]
        # Google is still working on it
        return self.call("GET", f"{IDENTITY}/groups:lookup", **{"groupKey.id": address})["name"]

    def delete_group(self, name):
        self.call("DELETE", f"{IDENTITY}/{name}")

    def check_gmail(self):
        self.call("GET", f"{GMAIL}/profile")
