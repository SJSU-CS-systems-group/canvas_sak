"""Access to Google for uncanvas-sak"""

import json
import os
import time
import webbrowser
from configparser import ConfigParser
from types import SimpleNamespace
from urllib.parse import quote

import click

from canvas_sak.core import config_ini, info, warn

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
    "uploads": [_SCOPE + "drive.readonly"],  # Google doesn't say that a file was uploaded to a form of uncanvas-sak
}

AUTH = "https://accounts.google.com/o/oauth2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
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
# how long to wait after each request that was one too many. they are counted per minute
TOO_MANY = (5, 10, 20, 40)
# the same for an API that was just turned on
API_WAIT = 300
API_POLL = 10


def are_related(domain, other):
    """Whether two domains are the same, or one is a part of the other, as students.school.edu of school.edu"""
    return domain == other or domain.endswith("." + other) or other.endswith("." + domain)


class GoogleError(click.ClickException):
    """uncertain is whether it might have worked anyway, and disabled whether the API is not turned on"""

    def __init__(self, message, uncertain=False, status=None, disabled=False):
        super().__init__(message)
        self.uncertain = uncertain
        self.status = status
        self.disabled = disabled

    def format_message(self):
        return f"Google: {self.message}"


def add_tab(number, name, frozen):
    """Return what a sheet needs to get a tab. frozen is how many rows stay at the top"""
    return {"addSheet": {"properties": {"sheetId": number, "title": name, "gridProperties": {
        "rowCount": 1000, "columnCount": 26, "frozenRowCount": frozen}}}}


def edit_url(form):
    return f"https://docs.google.com/forms/d/{form}/edit"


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


def libraries():
    """Return what is used of Google's libraries, which are only there if uncanvas-sak was asked for"""
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        raise GoogleError("the google libraries are missing. install them with: pip install 'canvas-sak[uncanvas]'")
    return SimpleNamespace(AuthorizedSession=AuthorizedSession, Credentials=Credentials, InstalledAppFlow=InstalledAppFlow)


def session_of(login):
    """Return the session for what is known about a login"""
    google = libraries()
    return google.AuthorizedSession(google.Credentials.from_authorized_user_info(login))


def has_browser():
    """Return whether there is a browser that can show the login to the user"""
    if "SSH_CONNECTION" in os.environ:
        return False  # it could open on the screen of this computer
    try:
        command = getattr(webbrowser.get(), "name", "").split() or [""]  # $BROWSER can have arguments
    except webbrowser.Error:
        return False
    # python also finds the ones for the terminal, where the login of Google doesn't work
    return os.path.basename(command[0]) not in ("www-browser", "links", "elinks", "lynx", "w3m")


def login(client, services):
    """Ask the user to log in with the browser, and return the session. client is what Google calls a client secret"""
    flows = libraries().InstalledAppFlow
    # the user can leave out some of the scopes, which is not an error
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    # the file has the addresses too, but with others somebody else would get the login
    config = {"client_id": client["client_id"], "client_secret": client["client_secret"], "auth_uri": AUTH, "token_uri": TOKEN}
    can_open = has_browser()
    if not can_open:
        info("there is no browser here, so open the address below yourself. if you do that on another computer, the last page "
             "doesn't load. then copy its address, and in another terminal on this computer run: curl 'THE ADDRESS'")
    try:
        flow = flows.from_client_config({"installed": config}, [s for name in services for s in SCOPES[name]])
        # without consent Google only gives a refresh token to the first login, and it is needed after an hour
        credentials = flow.run_local_server(port=0, timeout_seconds=300, prompt="consent", open_browser=can_open)
    except KeyboardInterrupt:
        # when something is blocked Google says so in the browser, and there is no answer to wait for
        raise GoogleError("stopped")
    except Exception as e:
        raise GoogleError(str(e) or type(e).__name__)
    content = json.loads(credentials.to_json())
    if not content.get("refresh_token"):
        raise GoogleError("Google did not give a refresh token, so the login can't be remembered")
    if credentials.granted_scopes is not None:
        content["scopes"] = list(credentials.granted_scopes)
    return session_of(content)


def save_login(session):
    """Remember a login for saved_login"""
    write_private(TOKEN_FILE, session.credentials.to_json())


def saved_login():
    """Return the session of the last login, or None if there isn't one"""
    if not os.path.exists(TOKEN_FILE):
        return None
    try:
        with open(TOKEN_FILE) as fd:
            return session_of(json.load(fd))
    except (OSError, ValueError, AttributeError) as e:
        raise GoogleError(f"{TOKEN_FILE} is not usable: {e}")


def connect(services):
    """Return a Google with the last login, if it includes the services"""
    session = saved_login()
    missing = [service for service in services if not session or service not in granted(session, services)]
    if missing:
        raise GoogleError(f"you are not logged in, or not for {', '.join(missing)}. run this first: uncanvas-sak help-me-setup")
    return Google(session)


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
        self.is_closed = False  # whether the school doesn't allow other accounts to answer a form
        self.is_changing = False  # whether a request can have changed something. it is for who sets it to False

    def request(self, method, url, body, params):
        """Return the response, and whether the API is not turned on"""
        self.is_changing = self.is_changing or method != "GET"
        try:
            response = self.session.request(method, url, json=body, params=params, timeout=60)
        except Exception as e:  # the network, or a login that has expired
            raise GoogleError(str(e), uncertain=method != "GET")
        if method != "GET" and 400 <= response.status_code < 500:  # Google refused it
            self.is_changing = False
        # the older APIs have another name for it
        return response, response.status_code == 403 and any(
            reason in response.text for reason in ("SERVICE_DISABLED", "accessNotConfigured"))

    def allows(self, service):
        return bool(granted(self.session, [service]))

    def send(self, method, url, body=None, **params):
        """Return the response, if it worked"""
        response, disabled = self.request(method, url, body, params)
        while disabled and self.patience > 0:
            if self.patience == API_WAIT:
                info("Google is still turning on the APIs. that can take a few minutes")
            self.patience -= API_POLL
            time.sleep(API_POLL)
            response, disabled = self.request(method, url, body, params)
        for seconds in TOO_MANY:
            if response.status_code != 429 and not (response.status_code == 403 and any(
                    f'"{reason}"' in response.text for reason in ("rateLimitExceeded", "userRateLimitExceeded"))):
                break
            time.sleep(seconds)
            response, disabled = self.request(method, url, body, params)
        if response.status_code >= 400:
            try:
                message = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = response.text[:200]
            raise GoogleError(message or f"error {response.status_code}", status=response.status_code, disabled=disabled,
                              uncertain=method != "GET" and response.status_code >= 500)
        return response

    def call(self, method, url, body=None, result=None, **params):
        """Return the content of the response, or only its result, if that is given"""
        response = self.send(method, url, body, **params)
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
            user = self.call("GET", f"{DRIVE}/about", result="user", fields="user")
            if not isinstance(user, dict) or not user.get("emailAddress"):
                raise GoogleError("it doesn't say who you are")
            self._email = user["emailAddress"]
        return self._email

    def delete_file(self, id):
        self.call("DELETE", f"{DRIVE}/files/{quote(id, safe='')}")

    def create_form(self, title):
        return self.call("POST", FORMS, {"info": {"title": title, "documentTitle": title}}, result="formId")

    def make_quiz(self, form_id):
        self.open_form(form_id, {"updateSettings": {"settings": {"quizSettings": {"isQuiz": True}}, "updateMask": "quizSettings.isQuiz"}})

    def create_submission_form(self, title, description, questions, template=None, properties=None):
        """questions are [(title, whether there is space for more than a line)], which come after the ones of the template.
        returns the id, and the link for students"""
        if template:
            # it would go into the folder of the template, which can be shared with others
            id = self.call("POST", f"{DRIVE}/files/{template}/copy", {"name": title, "appProperties": properties, "parents": ["root"]},
                           result="id", ignoreDefaultVisibility="true")
        else:
            id = self.create_form(title)
        try:
            form = self.call("GET", f"{FORMS}/{id}")
            self.open_form(id, {"updateFormInfo": {"info": {"title": title, "description": description},
                                                   "updateMask": "title,description"}}, *(
                {"createItem": {"location": {"index": index}, "item": {"title": question, "questionItem": {"question": {
                    "required": len(questions) == 1 and not template, "textQuestion": {"paragraph": is_long}}}}}}
                for index, (question, is_long) in enumerate(questions, len(form.get("items", [])))))
        except BaseException:
            self.discard_form(id)
            raise
        return id, form["responderUri"]

    def create_quiz_form(self, title, description, items):
        """Make a form that nobody can answer yet. returns the id, and the link for students"""
        id = self.create_form(title)
        try:
            self.set_form_state(id, False, False)  # a new form is open, so this comes before the questions
            self.hide_form(id)
            self.change_form(id, {"updateFormInfo": {"info": {"description": description}, "updateMask": "description"}},
                             {"updateSettings": {"settings": {"quizSettings": {"isQuiz": True}}, "updateMask": "quizSettings.isQuiz"}},
                             *({"createItem": {"location": {"index": index}, "item": item}} for index, item in enumerate(items)))
            return id, self.call("GET", f"{FORMS}/{id}", result="responderUri")
        except BaseException:
            self.discard_form(id)
            raise

    def discard_form(self, id):
        """Delete a form because of another problem, which must not get lost"""
        try:
            self.delete_file(id)
        except GoogleError as e:
            warn(f"there is a form that is not used, and could not be deleted: {edit_url(id)} {e.format_message()}")

    def read_questions(self, form_id):
        """Return {id: question with title, is_file, points, and has_key, which is whether Google can grade it}"""
        found = {}

        def add(title, question):
            grading = question.get("grading", {})
            found[question["questionId"]] = SimpleNamespace(
                title=title, is_file="fileUploadQuestion" in question, points=grading.get("pointValue", 0), has_key="correctAnswers" in grading)
        for item in self.call("GET", f"{FORMS}/{form_id}").get("items", []):
            if "questionItem" in item:
                add(item.get("title", ""), item["questionItem"]["question"])
            for question in item.get("questionGroupItem", {}).get("questions", []):  # the rows of a grid
                add(question.get("rowQuestion", {}).get("title", ""), question)
        return found

    def download(self, id, type):
        """Return the content of a file. a document of Google itself has none, so it is made into a PDF"""
        if type.startswith("application/vnd.google-apps."):
            return self.send("GET", f"{DRIVE}/files/{id}/export", mimeType="application/pdf").content
        return self.send("GET", f"{DRIVE}/files/{id}", alt="media").content

    def check_uploads(self):
        self.call("GET", f"{DRIVE}/files", pageSize=1, fields="files(id)")

    def read_responses(self, form_id):
        return self.list(f"{FORMS}/{form_id}/responses", "responses")

    def change_form(self, form_id, *requests):
        """Change a form, so that it also knows who answered it"""
        self.call("POST", f"{FORMS}/{form_id}:batchUpdate", {"requests": [{"updateSettings": {
            "settings": {"emailCollectionType": "VERIFIED"}, "updateMask": "emailCollectionType"}}, *requests]})

    def form_state(self, form_id):
        """Return whether students can see a form, and whether they can answer it"""
        state = self.call("GET", f"{FORMS}/{form_id}").get("publishSettings", {}).get("publishState", {})
        return state.get("isPublished", False), state.get("isAcceptingResponses", False)

    def can_answer(self, form_id):
        """Return whether others can answer a form when it is open. if somebody publishes it by hand, they often can't"""
        return any(p["type"] in ("anyone", "domain") and p.get("view") == "published" for p in self.form_permissions(form_id))

    def form_permissions(self, form_id):
        return self.list(f"{DRIVE}/files/{form_id}/permissions", "permissions", includePermissionsForView="published",
                         fields="nextPageToken,permissions(id,type,role,view)")

    def set_form_state(self, form_id, is_published, is_open):
        self.call("POST", f"{FORMS}/{form_id}:setPublishSettings", {
            "publishSettings": {"publishState": {"isPublished": is_published, "isAcceptingResponses": is_open}}})

    def open_form(self, form_id, *requests):
        """Change a form, and publish it for everybody with the link"""
        self.change_form(form_id, *requests)
        self.set_form_state(form_id, True, True)
        if not self.hide_form(form_id):
            self.let_answer(form_id)

    def hide_form(self, form_id):
        """Let nobody else see or change a form, and its answers. a school can have a rule that everybody in it can do that with
        new files. returns whether everybody can still answer it, which is the view published"""
        permissions = self.form_permissions(form_id)
        visible = [p for p in permissions if p["type"] in ("anyone", "domain") and p.get("view") != "published"]
        for permission in visible:
            self.unshare(form_id, permission["id"])
        return not visible and any(p["type"] == "anyone" for p in permissions)

    def let_answer(self, form_id):
        """Let everybody answer a form, or if the school doesn't allow that, everybody in it"""
        url, permission = f"{DRIVE}/files/{form_id}/permissions", {"role": "reader", "view": "published"}
        if not self.is_closed:
            try:
                self.call("POST", url, {**permission, "type": "anyone"})
                return
            except GoogleError as e:
                if e.status not in (400, 403):
                    raise
                self.is_closed = True
                warn(f"only accounts of {self.email.partition('@')[2]} can answer forms, because your school doesn't allow others")
        self.call("POST", url, {**permission, "type": "domain", "domain": self.email.partition("@")[2]})

    def create_sheet(self, title):
        return self.call("POST", SHEETS, {"properties": {"title": title}}, result="spreadsheetId")

    def list(self, url, result, **params):
        """Return everything that is on the pages of a list"""
        found = []
        while True:
            page = self.call("GET", url, **params)
            found += page.get(result, [])
            if not page.get("nextPageToken"):
                return found
            params["pageToken"] = page["nextPageToken"]

    def find_files(self, properties):
        """Return the files that have these private properties"""
        query = " and ".join(["trashed = false", *(f"appProperties has {{ key='{key}' and value='{value}' }}"
                                                   for key, value in properties.items())])
        return self.list(f"{DRIVE}/files", "files", q=query, pageSize=100,
                         fields="nextPageToken,files(id,appProperties,permissions(id,type,role,emailAddress))")

    def set_properties(self, id, properties):
        self.call("PATCH", f"{DRIVE}/files/{id}", {"appProperties": properties})

    def share(self, id, address, message):
        """Let somebody look at a file. Google mails them the link, which those without a Google account need"""
        self.call("POST", f"{DRIVE}/files/{id}/permissions", {"type": "user", "role": "reader", "emailAddress": address},
                  sendNotificationEmail="true", emailMessage=message)

    def unshare(self, id, permission):
        self.call("DELETE", f"{DRIVE}/files/{id}/permissions/{quote(permission, safe='')}")

    def create_private_sheet(self, title, tabs, requests=(), properties=None):
        """tabs has {id: (name, how many rows stay at the top)}, and requests what to put in them"""
        # without the parameter a school can have a rule that everybody in it can see new files
        id = self.call("POST", f"{DRIVE}/files", {"name": title, "mimeType": "application/vnd.google-apps.spreadsheet",
                                                  "appProperties": properties or {}}, result="id", ignoreDefaultVisibility="true")
        try:
            first = self.call("GET", f"{SHEETS}/{id}", result="sheets", fields="sheets(properties)")
            self.update_sheet(id, [
                *(add_tab(number, name, frozen) for number, (name, frozen) in tabs.items()),
                *({"deleteSheet": {"sheetId": sheet["properties"]["sheetId"]}} for sheet in first), *requests])
        except BaseException:
            self.delete_file(id)
            raise
        return id

    def read_sheet(self, id):
        """Return the tabs, with what somebody entered in the cells and what it is"""
        return self.call("GET", f"{SHEETS}/{id}", result="sheets", fields=(
            "sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)),"
            "data(startRow,startColumn,rowData(values(userEnteredValue,effectiveValue))))"))

    def update_sheet(self, id, requests):
        """Google does all of the requests, or none"""
        self.call("POST", f"{SHEETS}/{id}:batchUpdate", {"requests": requests})

    def who_can_see(self, id):
        """Return the permissions of a file"""
        return self.call("GET", f"{DRIVE}/files/{id}", result="permissions", fields="permissions(type,role,emailAddress,domain)")

    def whoami(self):
        return self.email

    def create_calendar(self, name):
        return self.call("POST", CALENDARS, {"summary": name}, result="id")

    def publish_calendar(self, id):
        self.call("POST", f"{CALENDARS}/{quote(id, safe='')}/acl", {"role": "reader", "scope": {"type": "default"}})

    def delete_calendar(self, id):
        self.call("DELETE", f"{CALENDARS}/{quote(id, safe='')}")

    def events(self, id):
        return self.list(f"{CALENDARS}/{quote(id, safe='')}/events", "items", maxResults=2500)

    def save_event(self, calendar, event, id=None):
        """id is the event that it replaces"""
        events = f"{CALENDARS}/{quote(calendar, safe='')}/events"
        if id:
            self.call("PUT", f"{events}/{quote(id, safe='')}", event)
        else:
            self.call("POST", events, event)

    def delete_event(self, calendar, id):
        self.call("DELETE", f"{CALENDARS}/{quote(calendar, safe='')}/events/{quote(id, safe='')}")

    def customer(self):
        """Return the id that Google has for the school. only the groups that the user is in tell it"""
        if google_config().get("customer"):
            return "customers/" + google_config()["customer"].removeprefix("customers/")
        email = self.email.replace("'", "\\'")
        try:
            # the documentation says that the query needs a label too, but Google doesn't take it with one
            found = self.call("GET", f"{IDENTITY}/groups/-/memberships:searchDirectGroups", pageSize=1000,
                              query=f"member_key_id == '{email}'").get("memberships", [])
        except GoogleError as e:
            if not e.disabled:  # that says enough
                e.message = f"looking up the id of your school: {e}"
            raise
        school = self.email.partition("@")[2].lower()

        def distance(membership):
            """the user can be in groups of other schools too, which have another customer id"""
            domain = membership.get("groupKey", {}).get("id", "").partition("@")[2].lower()
            return 0 if domain == school else 1 if are_related(domain, school) else 2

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

    def find_group_or_none(self, address):
        try:
            return self.find_group(address)
        except GoogleError as e:
            # Google answers 403 for a group that isn't there, as for one that the user may not see
            if e.status in (403, 404) and not e.disabled:
                return None
            raise

    def members(self, group):
        """Return {resource name: (email, {roles})}"""
        return {member["name"]: (member["preferredMemberKey"]["id"].lower(), {role["name"] for role in member["roles"]})
                for member in self.list(f"{IDENTITY}/{group}/memberships", "memberships", pageSize=1000)}

    def find_member(self, group, email):
        """Return the resource name, also if Google has another address for them, or None"""
        try:
            return self.call("GET", f"{IDENTITY}/{group}/memberships:lookup", result="name", **{"memberKey.id": email})
        except GoogleError as e:
            if e.status in (400, 403, 404) and not e.disabled:
                return None
            raise

    def add_member(self, group, email):
        operation = self.call("POST", f"{IDENTITY}/{group}/memberships", {"preferredMemberKey": {"id": email}, "roles": [{"name": "MEMBER"}]})
        self.finish(operation, f"adding {email} to the group", lambda: self.find_member(group, email))

    def remove_member(self, group, name, email):
        """name is the resource name"""
        operation = self.call("DELETE", f"{IDENTITY}/{name}")
        self.finish(operation, f"removing {email} from the group", lambda: None if name in self.members(group) else {})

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

    def describe_group(self, group):
        return self.call("GET", f"{IDENTITY}/{group}").get("description", "")

    def change_group(self, group, description):
        operation = self.call("PATCH", f"{IDENTITY}/{group}", {"description": description}, updateMask="description")
        self.finish(operation, "changing the description of the group", lambda: {} if self.describe_group(group) == description else None)

    def create_group(self, address, name, customer, description=""):
        """Returns the resource name of the group, or None if Google didn't say it. customer is what customer() returns"""
        def is_there():
            try:
                return {"name": self.find_group(address)}
            except GoogleError:
                return None

        try:
            operation = self.call("POST", f"{IDENTITY}/groups", {
                "parent": customer, "groupKey": {"id": address}, "displayName": name, "labels": {GROUP_LABEL: ""},
                "description": description},
                initialGroupConfig="WITH_INITIAL_OWNER")
        except GoogleError as e:
            if e.status == 403 and not e.disabled and not google_config().get("customer"):
                e.message = (f"{e}. your school might not allow it. if a part of it has an id of its own, "
                          "add customer=C... to [GOOGLE]")
            raise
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

    def send_mail(self, raw):
        """Return the id of the message"""
        return self.call("POST", f"{GMAIL}/messages/send", {"raw": raw}, result="id")

    def message_id(self, id):
        """Return what other programs call the message. Gmail doesn't take the one that it was sent with"""
        headers = self.call("GET", f"{GMAIL}/messages/{id}", format="metadata", metadataHeaders="Message-ID")["payload"]["headers"]
        return headers[0]["value"]

    def find_threads(self, query, everywhere=False):
        """Return the ids. everywhere is also in the trash and in spam"""
        return [thread["id"] for thread in self.list(f"{GMAIL}/threads", "threads", q=query, maxResults=500, **(
            {"includeSpamTrash": "true"} if everywhere else {}))]

    def read_messages(self, thread):
        messages = self.call("GET", f"{GMAIL}/threads/{thread}", result="messages", format="full")
        for message in messages:
            parts = [message["payload"]]
            for part in parts:
                parts += part.get("parts", [])
                body = part.get("body", {})
                # a long text is not in the message
                if part.get("mimeType", "").startswith("text/") and not part.get("filename") and "attachmentId" in body and "data" not in body:
                    body["data"] = self.call("GET", f"{GMAIL}/messages/{message['id']}/attachments/{body['attachmentId']}", result="data")
        return messages

    def read_thread(self, id):
        """Return the subject, and when the last message came, in milliseconds"""
        messages = self.call("GET", f"{GMAIL}/threads/{id}", result="messages", format="metadata", metadataHeaders="Subject")
        headers = messages[0].get("payload", {}).get("headers", [])
        return next((header["value"] for header in headers if header["name"].lower() == "subject"), ""), max(
            int(message["internalDate"]) for message in messages)

    def archive_thread(self, id):
        self.call("POST", f"{GMAIL}/threads/{id}/modify", {"removeLabelIds": ["INBOX"]})

    def check_gmail(self):
        self.call("GET", f"{GMAIL}/profile")
