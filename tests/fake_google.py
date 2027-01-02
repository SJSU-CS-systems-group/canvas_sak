"""The parts of Google that uncanvas-sak uses, in memory. It is used in place of a requests session"""

import base64
import copy
import datetime
import email
import email.message
import email.policy
import itertools
import json
import json as json_module
import re
from types import SimpleNamespace
from urllib.parse import unquote


def canvas_scores(assignments, scores, is_weighted=None):
    """Return the current and the final score as canvas calculates them. assignments has (group, weight of the group,
    points) or None for one that doesn't count, and scores has None for what isn't graded. is_weighted is whether a group
    has a weight, if that can be one without assignments"""
    result = []
    for entries in ([(a, s) for a, s in zip(assignments, scores) if a and isinstance(s, (int, float))],
                    [(a, s if isinstance(s, (int, float)) else 0) for a, s in zip(assignments, scores) if a]):
        weights = {group: weight or 0 for (group, weight, _), _ in entries}
        sums = {group: (sum(s for a, s in entries if a[0] == group), sum(a[2] for a, _ in entries if a[0] == group))
                for group in weights}
        if is_weighted or any(a and a[1] for a in assignments):
            sums = {group: sum_ for group, sum_ in sums.items() if sum_[1]}
            whole = sum(weights[group] for group in sums)
            total = sum(weights[group] * score / points for group, (score, points) in sums.items())
            result.append(round(total * 100 / min(whole, 100), 2) if whole else None)
        else:
            score, points = (sum(column) for column in zip(*sums.values())) if sums else (0, 0)
            result.append(round(score * 100 / points, 2) if points else None)
    return result


class FakeTab:
    """What is in the cells. it doesn't calculate formulas, but has the scores that canvas would have"""
    weights = {}  # id of an assignment group: weight

    def __init__(self, title, rowCount=1000, columnCount=26, **_):
        self.title, self.rows, self.columns = title, rowCount, columnCount
        self.cells = {}  # (row, column): a number, a text, a bool, or {"formulaValue": text}

    def set(self, row, column, value):
        self.cells.pop((row, column), None)
        if value:
            (kind, content), = value.items()
            assert (kind, type(content)) in [("numberValue", int), ("numberValue", float), ("stringValue", str), ("formulaValue", str)]
            self.cells[row, column] = value if kind == "formulaValue" else content

    def table(self):
        """as a list of lists, without the formulas"""
        rows = max((row for row, _ in self.cells), default=-1) + 1
        columns = max((column for _, column in self.cells), default=-1) + 1
        return [[self.value(row, column) for column in range(columns)] for row in range(rows)]

    def value(self, row, column):
        value = self.cells.get((row, column))
        if not isinstance(value, dict) or "error" in value:
            return value
        if "value" in value:  # of a formula of somebody else
            return value["value"]
        columns = [c for c in range(self.columns) if isinstance(self.cells.get((1, c)), int)]
        scores = canvas_scores([(self.cells[3, c], self.weights.get(self.cells[3, c]), self.cells[4, c]) if (3, c) in self.cells
                                else None for c in columns], [self.cells.get((row, c)) for c in columns])
        return scores[["Current score", "Final score"].index(self.cells[0, column])]

    def read(self, number, has_data):
        properties = {"properties": {"sheetId": number, "title": self.title,
                                     "gridProperties": {"rowCount": self.rows, "columnCount": self.columns}}}
        if not has_data:
            return properties

        def extended(value):
            kind = "boolValue" if isinstance(value, bool) else "stringValue" if isinstance(value, str) else "numberValue"
            return {kind: value}

        def cell(row, column):
            entered = self.cells.get((row, column))
            if entered is None:
                return {}
            value = self.value(row, column)
            if isinstance(value, dict):  # a formula of somebody else, as {"formulaValue", "error"}
                return {"userEnteredValue": {"formulaValue": value["formulaValue"]},
                        "effectiveValue": {"errorValue": {"type": "ERROR", "message": value["error"]}}}
            effective = {"effectiveValue": extended("" if value is None else value)}
            if isinstance(entered, dict) and "formulaValue" not in entered:
                return effective  # it comes from an array formula in another cell
            return {"userEnteredValue": {"formulaValue": entered["formulaValue"]} if isinstance(entered, dict) else extended(entered),
                    **effective}
        table = self.table()
        return {**properties, "data": [{"rowData": [
            {"values": [cell(row, column) for column in range(len(line))]} if any((row, column) in self.cells for column in range(len(line))) else {}
            for row, line in enumerate(table)]}] if table else [{}]}


def simple(text):
    """Gmail ignores brackets and the like"""
    return " ".join(re.findall(r"\w+", text.lower()))


def payload_of(message):
    """Return an EmailMessage as Gmail has it"""
    payload = {"mimeType": message.get_content_type(), "filename": message.get_filename() or "",
               "headers": [{"name": name, "value": str(value)} for name, value in message.items()]}
    if message.is_multipart():
        return {**payload, "body": {"size": 0}, "parts": [payload_of(part) for part in message.iter_parts()]}
    return {**payload, "body": {"data": base64.urlsafe_b64encode(message.get_payload(decode=True)).decode().rstrip("=")}}


def checked(email, result="pass", envelope=None):
    """Return what Gmail writes about who sent a message"""
    domain, envelope = email.partition("@")[2], envelope or email
    return (f"mx.google.com;       dkim={result} header.i=@{domain} header.s=google header.b=oQqOFZsh;       arc=pass (i=1);       spf={result} "
            f"(google.com: domain of {envelope.lower()} designates 209.85.220.41 as permitted sender) smtp.mailfrom={envelope};       dmarc={result} "
            f"(p=NONE sp=QUARANTINE dis=NONE) header.from={domain};       dara=neutral header.i=@school.edu")


class FakeGoogle:
    def __init__(self, email="prof@school.edu", groups=("staff@school.edu",)):
        self.email = email
        self.files, self.calendars, self.groups = {}, {}, {}
        self.sheets = {}  # id: {number of the tab: FakeTab}
        self.locales = {}  # id of the sheet: locale, if it is not the one of the user
        self.text_tabs = set()  # (id of the sheet, number of the tab) for what is formatted as text
        self.events = {}  # id of a calendar: {id: event}
        self.sent = []  # (address, subject, text). also what Google mails when something is shared
        self.is_closed = False  # whether the school doesn't allow sharing with other accounts
        self.uploads = {}  # id: what is in it. None is a file that Google doesn't give away
        self.threads = {}  # id: {"subject", "dates": [milliseconds], "labels"}
        self.denied = {}  # regular expression for "METHOD url": (status, message)
        self.lost = []  # regular expressions for requests that work, but whose response doesn't arrive
        self.garbled = {}  # regular expression for requests that work: the text of the response
        self.starting = {}  # regular expression for "METHOD url": how many times its API is still turned off
        self.interrupt = []  # regular expressions for requests that work, but the user presses ctrl-c
        # how many lookups it takes until a group is there, or gone. None is never
        self.creating = self.deleting = 0
        self.operation_error = {}  # "create" or "delete": message
        self.pending = {}  # address: [lookups to go, what to do then]
        self.calls = []
        self.ids = itertools.count(1)
        for address in groups:
            customer = "C01" if address.endswith("school.edu") else "C99"
            self.groups[f"groups/{next(self.ids)}"] = {"groupKey": {"id": address}, "parent": f"customers/{customer}"}
        self.existing_groups = dict(self.groups)
        self.members = {name: {} for name in self.groups}  # name of a group: {id of the member: (email, [roles])}
        self.allows_outside = True  # whether groups can have members from outside the school
        self.hidden_groups = []  # the ones that the user can't see
        self.private_members = set()  # names of groups that don't show who is in them
        self.changing = None  # what Google answers if it doesn't change a group, or not yet
        self.removing = None  # what Google answers if it doesn't remove a member, or not yet
        self.aliases = {}  # another address: the one that Google shows
        self.parts = {}  # id: the content of a part of a mail that is too long to be in it
        self.mails = []  # what is in Gmail because of a group: {"id", "threadId", "labelIds", "internalDate", "payload"}

    def request(self, method, url, json=None, params=None, timeout=None):
        assert timeout
        self.calls.append((method, url, json, params))
        for pattern, (status, message) in self.denied.items():
            if re.search(pattern, f"{method} {url}"):
                return self.response(status, {"error": {"code": status, "message": message}})
        for pattern, times in self.starting.items():
            if times and re.search(pattern, f"{method} {url}"):
                self.starting[pattern] -= 1
                return self.response(403, {"error": {
                    "code": 403, "message": "the API has not been used in project 1 before or it is disabled",
                    "status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}})
        for pattern, handler in self.handlers.items():
            m = re.fullmatch(pattern, f"{method} {url}")
            if m:
                result = handler(self, json or {}, params or {}, *(unquote(g) for g in m.groups()))
                if any(re.search(lost, f"{method} {url}") for lost in self.lost):
                    raise ConnectionError("read timed out")
                if any(re.search(interrupt, f"{method} {url}") for interrupt in self.interrupt):
                    raise KeyboardInterrupt
                for garbled, text in self.garbled.items():
                    if re.search(garbled, f"{method} {url}"):
                        return SimpleNamespace(status_code=200, content=text.encode(), text=text,
                                               json=lambda: json_module.loads(text))
                if isinstance(result, SimpleNamespace):
                    return result
                return self.response(200, result) if result is not None else self.response(204, None)
        raise AssertionError(f"unexpected request: {method} {url}")

    @staticmethod
    def response(status, content):
        text = "" if content is None else json.dumps(content)
        return SimpleNamespace(status_code=status, content=text.encode(), text=text, json=lambda: json.loads(text))

    def about(self, body, params):
        return {"user": {"emailAddress": self.email}}

    def create_form(self, body, params):
        assert set(body["info"]) <= {"title", "documentTitle"}  # Google accepts nothing else here
        id = f"form{next(self.ids)}"
        # everybody with the link can answer a new form
        self.files[id] = {"title": body["info"]["title"], "published": True, "accepting": True, "settings": {}, "items": [], "responses": [],
                          "name": body["info"].get("documentTitle", "Untitled form"), "permissions": [  # a school can have a rule that adds the second one
                              {"id": "1", "type": "user", "role": "owner", "emailAddress": self.email},
                              {"id": "2", "type": "domain", "role": "reader", "domain": "school.edu"}]}
        return {"formId": id, "responderUri": f"https://docs.google.com/forms/d/e/{id}/viewform"}

    def update_form(self, body, params, id):
        for request in body["requests"]:
            (kind, change), = request.items()
            if kind == "createItem":
                assert change["location"]["index"] == len(self.files[id]["items"])
                problem = self.check_item(change["item"])
                if problem:
                    return self.response(400, {"error": {"code": 400, "message": problem}})
                if "questionItem" in change["item"]:
                    change["item"]["questionItem"]["question"]["questionId"] = f"{next(self.ids):08x}"
                self.files[id]["items"].append(change["item"])
            elif kind == "updateFormInfo":
                assert set(change["updateMask"].split(",")) == set(change["info"])
                self.files[id].update(change["info"])
            else:
                self.files[id]["settings"].update(request["updateSettings"]["settings"])
        return {}

    @staticmethod
    def check_item(item):
        """Return what Google says about it, or None. this is what it really does"""
        question = item.get("questionItem", {}).get("question", {})
        choices, grading = question.get("choiceQuestion", {}), question.get("grading", {})
        values = [option["value"] for option in choices.get("options", [])]
        has_key = bool(grading.get("correctAnswers", {}).get("answers"))
        if any("\n" in text for text in [item.get("title", ""), *values]):
            return "Displayed text cannot contain newlines"
        if len(set(values)) < len(values):
            return "ChoiceQuestion.options cannot contain duplicate values"
        if not isinstance(grading.get("pointValue", 0), int):
            return "Invalid value at point_value (TYPE_INT32)"
        if (has_key or choices) and "generalFeedback" in grading:  # also for choices without a key
            return "General feedback may only be set for non-autograded questions."
        if not choices and ("whenRight" in grading or "whenWrong" in grading):
            return "Correct/incorrect answer feedback can only be set for multiple choice questions."

    def get_form(self, body, params, id):
        if id not in self.files:
            return self.response(404, {"error": {"message": "Requested entity was not found."}})
        return {"formId": id, "responderUri": f"https://docs.google.com/forms/d/e/{id}/viewform",
                "publishSettings": {"publishState": {**({"isPublished": True} if self.files[id]["published"] else {}), **(
                    {"isAcceptingResponses": True} if self.files[id]["accepting"] else {})}},
                **({"items": self.files[id]["items"]} if self.files[id]["items"] else {})}

    def get_responses(self, body, params, id):
        """two on each page"""
        if id not in self.files:
            return self.response(404, {"error": {"message": "Requested entity was not found."}})
        start = int(params.get("pageToken", 0))
        page = {"responses": self.files[id]["responses"][start:start + 2]}
        return {**page, "nextPageToken": str(start + 2)} if len(self.files[id]["responses"]) > start + 2 else page if page["responses"] else {}

    def answer(self, id, email, time, *texts):
        """as a student does it. None is a question without an answer, and a list is what was chosen from several"""
        form = self.files[id]
        assert form["published"] and form["accepting"] and any(p.get("view") == "published" and (
            p["type"] == "anyone" or email.endswith("@" + p["domain"])) for p in form["permissions"])
        answers = {}
        for asked, text in zip(self.asked(id), texts):
            question = asked["questionId"]
            several = text if isinstance(text, list) else [text]
            if text is not None and isinstance(several[0], dict):
                answers[question] = {"questionId": question, "fileUploadAnswers": {"answers": several}}
            elif text is not None:
                answers[question] = {"questionId": question, "textAnswers": {"answers": [{"value": value} for value in several]}}
            if text is not None and "grading" in asked:
                # it compares upper and lower case, and says nothing about 0 points, or if somebody has to grade it
                right = [key["value"] for key in asked["grading"].get("correctAnswers", {}).get("answers", [])]
                is_right = set(several) == set(right) if asked.get("choiceQuestion", {}).get("type") == "CHECKBOX" else text in right
                answers[question]["grade"] = {"score": asked["grading"]["pointValue"], "correct": True} if is_right else {}
        form["responses"].append(self.add_total({
            "responseId": f"r{next(self.ids)}", "respondentEmail": email, "createTime": time, "lastSubmittedTime": time,
            **({"answers": answers} if answers else {})}))

    def asked(self, id):
        return [question for item in self.files[id]["items"] for question in (
            [item["questionItem"]["question"]] if "questionItem" in item else item.get("questionGroupItem", {}).get("questions", []))]

    @staticmethod
    def add_total(response):
        """there is none for 0 points"""
        total = sum(answer.get("grade", {}).get("score", 0) for answer in response.get("answers", {}).values())
        response.pop("totalScore", None)
        return {**response, **({"totalScore": total} if total else {})}

    def grade(self, id, email, number, score, feedback=None):
        """as the instructor does it in the form, for the last answer of a student"""
        responses = self.files[id]["responses"]
        place = max(i for i, response in enumerate(responses) if response["respondentEmail"] == email)
        grade = {**({"score": score} if score else {}), **({"feedback": {"text": feedback}} if feedback else {})}
        responses[place]["answers"][self.asked(id)[number]["questionId"]]["grade"] = grade
        responses[place] = self.add_total(responses[place])

    def copy_file(self, body, params, id):
        """only for forms. nobody can answer the copy before it is published"""
        assert params == {"ignoreDefaultVisibility": "true"}
        new = f"form{next(self.ids)}"
        self.files[new] = {**copy.deepcopy(self.files[id]), "published": False, "accepting": False, "responses": [], "name": body["name"], "permissions": [
            {"id": "1", "type": "user", "role": "owner", "emailAddress": self.email}]}
        self.files[new]["parents"] = body.get("parents", self.files[id].get("parents", ["root"]))
        self.files[new]["appProperties"] = {**self.files[id].get("appProperties", {}), **body["appProperties"]}
        return {"id": new}

    def add_file_question(self, id):
        """as the user does it by hand, because programs can't"""
        self.files[id]["items"].append({"title": "Your files", "questionItem": {"question": {
            "questionId": f"{next(self.ids):08x}", "fileUploadQuestion": {"types": ["ANY"], "maxFiles": 10}}}})

    def upload(self, name, content, type="text/plain"):
        """Return what a student answers with a file. only a login that can see all of the files can read it"""
        id = f"upload{next(self.ids)}"
        self.uploads[id] = content
        return {"fileId": id, "fileName": name, "mimeType": type}

    def read_upload(self, params, id):
        if id not in self.uploads or not any(scope.endswith("/drive.readonly") for scope in self.credentials.scopes):
            return self.response(404, {"error": {"code": 404, "message": f"File not found: {id}."}})
        assert params == {"alt": "media"}
        if self.uploads[id] is None:
            return self.response(403, {"error": {"code": 403, "message": "This file has been identified as malware"}})
        return SimpleNamespace(status_code=200, content=self.uploads[id], text="")

    def export_file(self, body, params, id):
        assert params == {"mimeType": "application/pdf"}
        if self.uploads[id] is None:  # as a form, or a script
            return self.response(400, {"error": {"code": 400, "message": "Export only supports Docs Editors files."}})
        return SimpleNamespace(status_code=200, content=self.uploads[id], text="")

    def publish_form(self, body, params, id):
        state = body["publishSettings"]["publishState"]
        assert state["isPublished"] or not state["isAcceptingResponses"]
        self.files[id].update(published=state["isPublished"], accepting=state["isAcceptingResponses"])
        return {}

    def create_sheet(self, body, params):
        id = f"sheet{next(self.ids)}"
        self.files[id] = body
        return {"spreadsheetId": id}

    def delete_file(self, body, params, id):
        del self.files[id]

    def create_calendar(self, body, params):
        id = f"c{next(self.ids)}@group.calendar.google.com"
        self.calendars[id] = {**body, "acl": []}
        return {"id": id, **body}

    def share_calendar(self, body, params, id):
        self.calendars[id]["acl"].append(body)
        return body

    def delete_calendar(self, body, params, id):
        del self.calendars[id]

    def my_groups(self, body, params):
        # the documentation says that it needs a label too, but this is the only one that Google takes
        # an apostrophe would end the text
        if params["query"] != "member_key_id == '{}'".format(self.email.replace("'", "\\'")):
            return self.response(400, {"error": {"code": 400, "message": "Request contains an invalid argument."}})
        return {"memberships": [{"group": name, "groupKey": group["groupKey"]} for name, group in self.groups.items()]}

    def get_group(self, body, params, id):
        return {"name": f"groups/{id}", **self.groups[f"groups/{id}"]}

    def create_group(self, body, params):
        assert params == {"initialGroupConfig": "WITH_INITIAL_OWNER"}
        if any(group["groupKey"] == body["groupKey"] for group in [*self.groups.values(), *self.hidden_groups]):
            return self.response(409, {"error": {"code": 409, "message": "Error(2014): Entity already exists"}})
        if body["parent"] != "customers/C01":
            return self.response(403, {"error": {"code": 403, "message": f"not a domain of {body['parent']}"}})
        if "create" in self.operation_error:
            return {"done": True, "error": {"code": 9, "message": self.operation_error["create"]}}
        name = f"groups/{next(self.ids)}"

        def create():
            self.groups[name] = body
            self.members[name] = {str(next(self.ids)): (self.email, ["OWNER", "MEMBER"])}
        return self.operation(self.creating, body["groupKey"]["id"], create, {"name": name})

    def delete_group(self, body, params, id):
        if "delete" in self.operation_error:
            return {"done": True, "error": {"code": 9, "message": self.operation_error["delete"]}}
        address = self.groups[f"groups/{id}"]["groupKey"]["id"]
        return self.operation(self.deleting, address, lambda: self.groups.pop(f"groups/{id}"), {})

    def operation(self, lookups, address, action, response):
        if lookups == 0:
            action()
            return {"done": True, "response": response}
        self.pending[address] = [lookups, action]
        return {"name": "operations/1"}

    def lookup_group(self, body, params):
        address = params["groupKey.id"]
        if self.pending.get(address, [None])[0]:
            self.pending[address][0] -= 1
            if self.pending[address][0] == 0:
                self.pending.pop(address)[1]()
        for name, group in self.groups.items():
            if group["groupKey"]["id"] == address:
                return {"name": name}
        # Google doesn't say which of the two it is
        return self.response(403, {"error": {"code": 403, "message": f"Permission denied for resource {address} (or it may not exist)."}})

    def change_group(self, body, params, id):
        assert params == {"updateMask": "description"} and list(body) == ["description"]
        if self.changing:
            return self.changing
        self.groups[f"groups/{id}"].update(body)
        return {"done": True, "response": {}}

    def find_member(self, group, email):
        email = self.aliases.get(email.lower(), email.lower())
        return next((id for id, (other, _) in self.members[f"groups/{group}"].items() if other.lower() == email), None)

    def get_members(self, body, params, group):
        if f"groups/{group}" not in self.groups or f"groups/{group}" in self.private_members:
            return self.response(403, {"error": {"code": 403, "message": "Permission denied for membership resource (or it may not exist)."}})
        return self.page([{"name": f"groups/{group}/memberships/{id}", "preferredMemberKey": {"id": email}, "roles": [{"name": role} for role in roles]}
                          for id, (email, roles) in self.members[f"groups/{group}"].items()], "memberships", params)

    def lookup_member(self, body, params, group):
        id = self.find_member(group, params["memberKey.id"])
        if not id:
            return self.response(404, {"error": {"code": 404, "message": "Membership does not exist."}})
        return {"name": f"groups/{group}/memberships/{id}"}

    def add_member(self, body, params, group):
        email = body["preferredMemberKey"]["id"]
        assert body["roles"] == [{"name": "MEMBER"}]
        if "nobody" in email:
            return self.response(404, {"error": {"code": 404, "message": f"{email} does not exist"}})
        if not self.allows_outside and email.partition("@")[2] != self.email.partition("@")[2]:
            return self.response(400, {"error": {"code": 400, "message": f"Error(4023): Cannot create membership in group 'groups/{group}' for member "
                                                 f"'{email}' because the group does not allow members outside the organization"}})
        if self.find_member(group, email):
            return self.response(409, {"error": {"code": 409, "message": "already exists"}})
        id = str(next(self.ids))
        self.members[f"groups/{group}"][id] = (self.aliases.get(email.lower(), email), ["MEMBER"])
        return {"done": True, "response": {"name": f"groups/{group}/memberships/{id}"}}

    def remove_member(self, body, params, group, id):
        if self.removing:
            return self.removing
        del self.members[f"groups/{group}"][id]
        return {"done": True, "response": {}}

    # sheets

    def create_file(self, body, params):
        assert params == {"ignoreDefaultVisibility": "true"}  # the school can make new files visible for everybody in it
        assert body["mimeType"] == "application/vnd.google-apps.spreadsheet"
        id = f"sheet{next(self.ids)}"
        assert all(len((key + value).encode()) <= 124 for key, value in body["appProperties"].items())
        self.files[id] = {"name": body["name"], "appProperties": body["appProperties"], "permissions": [
            {"id": "1", "type": "user", "role": "owner", "emailAddress": self.email}]}
        self.sheets[id] = {77: FakeTab("Sheet1")}
        return {"id": id}

    def get_file(self, body, params, id):
        if id.startswith("upload"):
            return self.read_upload(params, id)
        if id not in self.files:
            return self.response(404, {"error": {"code": 404, "message": f"File not found: {id}."}})
        return {"id": id, **self.files[id]}

    def list_files(self, body, params):
        assert params["pageSize"] <= 100  # Google has no more on a page that has the permissions
        if "q" not in params:
            return self.page(list(self.files), "files", params)
        prefix, *conditions = params["q"].split(" and appProperties")
        assert prefix == "trashed = false" and conditions
        wanted = [re.fullmatch(r" has \{ key='(\w+)' and value='([^']+)' \}", condition).groups() for condition in conditions]
        return self.page([{"id": id, **file} for id, file in self.files.items()
                          if all(file.get("appProperties", {}).get(key) == value for key, value in wanted)], "files", params)

    def page(self, things, name, params, size=2):
        """the pages are small, so that the tests have more than one"""
        start = int(params.get("pageToken", 0))
        more = {"nextPageToken": str(start + size)} if start + size < len(things) else {}
        return {**({name: things[start:start + size]} if things else {}), **more}

    def change_file(self, body, params, id):
        assert list(body) == ["appProperties"]
        self.files[id].setdefault("appProperties", {}).update(body["appProperties"])
        return {"id": id}

    def get_permissions(self, body, params, id):
        assert params["includePermissionsForView"] == "published"  # without it, those who can answer are missing
        return self.page(self.files[id]["permissions"], "permissions", params)

    def share_file(self, body, params, id):
        if body["type"] != "user":
            assert (body["role"], body["view"]) == ("reader", "published")  # only to answer a form
            if body["type"] == "anyone" and self.is_closed:
                return self.response(403, {"error": {"code": 403, "message": "Sharing outside of the domain is not allowed"}})
            self.files[id]["permissions"].append({**body, "id": f"p-{body['type']}"})
            return {}
        assert (body["type"], body["role"], params["sendNotificationEmail"]) == ("user", "reader", "true")
        if "nobody" in body["emailAddress"]:
            return self.response(400, {"error": {"code": 400, "message": "Bad Request. there is no such address"}})
        # the address can come back in another form
        self.files[id]["permissions"].append({**body, "id": f"p{next(self.ids)}", "emailAddress": body["emailAddress"].replace("+", ".")})
        self.sent.append((body["emailAddress"], "shared with you", params["emailMessage"]))
        return {}

    def unshare_file(self, body, params, id, permission):
        permissions = self.files[id]["permissions"]
        permissions.remove(next(p for p in permissions if p["id"] == permission))

    def read_sheet(self, body, params, id):
        if id not in self.sheets:
            return self.response(404, {"error": {"code": 404, "message": "Requested entity was not found."}})
        return {"sheets": [tab.read(number, "data" in params["fields"]) for number, tab in self.sheets[id].items()]}

    def update_sheet(self, body, params, id):
        tabs = copy.deepcopy(self.sheets[id])
        for request in body["requests"]:
            (kind, request), = request.items()
            if kind == "addSheet":
                properties = request["properties"]
                assert properties["sheetId"] not in tabs and properties["title"] not in [tab.title for tab in tabs.values()]
                tabs[properties["sheetId"]] = FakeTab(properties["title"], **properties.get("gridProperties", {}))
            elif kind == "deleteSheet":
                del tabs[request["sheetId"]]
            elif kind == "updateCells":
                assert request["fields"] == "userEnteredValue"
                if "range" in request:
                    assert list(request["range"]) == ["sheetId"] and "rows" not in request
                    tabs[request["range"]["sheetId"]].cells.clear()
                    continue
                start = request["start"]
                tab = tabs[start["sheetId"]]
                for row, cells in enumerate(request["rows"], start["rowIndex"]):
                    for column, cell in enumerate(cells["values"], start["columnIndex"]):
                        if row >= tab.rows or column >= tab.columns:
                            return self.response(400, {"error": {"code": 400, "message": "it is outside of the grid"}})
                        tab.set(row, column, cell.get("userEnteredValue"))
            elif kind == "updateSpreadsheetProperties":
                assert request["fields"] == "locale"
                self.locales[id] = request["properties"]["locale"]
            elif kind == "appendDimension":
                tab = tabs[request["sheetId"]]
                tab.rows += request["length"] * (request["dimension"] == "ROWS")
                tab.columns += request["length"] * (request["dimension"] == "COLUMNS")
            else:
                assert kind in ("repeatCell", "updateDimensionProperties"), kind  # only how it looks
                if request.get("fields") == "userEnteredFormat.numberFormat":
                    self.text_tabs.add((id, request["range"]["sheetId"]))
        self.sheets[id] = tabs
        return {"replies": []}

    # calendar

    def list_events(self, body, params, id):
        if id not in self.calendars:
            return self.response(404, {"error": {"code": 404, "message": "Not Found"}})
        events = []
        for key, event in self.events.get(id, {}).items():
            event = {"id": key, **copy.deepcopy(event)}
            for name in "start", "end":  # Google answers with the time zone of the calendar, and leaves out what is empty
                if "dateTime" in event[name]:
                    date = datetime.datetime.fromisoformat(event[name]["dateTime"].replace("Z", "+00:00"))
                    event[name]["dateTime"] = date.astimezone(datetime.timezone(datetime.timedelta(hours=-8))).isoformat()
            events.append({name: value for name, value in event.items() if value != ""})
        return self.page(events, "items", params)

    def save_event(self, body, params, calendar, id=None):
        assert body["start"]["dateTime"] < body["end"]["dateTime"]
        if id:
            assert id in self.events[calendar]
        self.events.setdefault(calendar, {})[id or f"e{next(self.ids)}"] = body
        return body

    def delete_event(self, body, params, calendar, id):
        del self.events[calendar][id]

    # gmail

    def send_mail(self, body, params):
        message = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=email.policy.default)
        self.sent.append((message["To"], message["Subject"], message.get_body(("plain",)).get_content().replace("\r\n", "\n")))
        if not any(group["groupKey"]["id"] == message["To"] for group in self.groups.values()):
            return {"id": "m1"}
        del message["Message-ID"]  # Gmail has its own
        message["From"] = f"Prof <{self.email}>"
        return {"id": self.add_mail(message, self.now(), ["SENT"])}

    @staticmethod
    def now():
        return datetime.datetime.now(datetime.timezone.utc).isoformat()

    def add_mail(self, message, time, labels):
        """Return the id of a message that gets into Gmail. time is an ISO date"""
        id = f"m{next(self.ids)}"
        if not message["Message-ID"]:
            message["Message-Id"] = f"<{id}@mail.test>"
        answered = [mail for mail in self.mails if mail["message_id"] in (message["References"] or "")]
        same = [mail for mail in answered if simple(mail["subject"]) in simple(message["Subject"])]  # Gmail starts a new one for another subject
        self.mails.append({"id": id, "threadId": same[0]["threadId"] if same else id, "labelIds": labels, "payload": payload_of(message),
                           "internalDate": str(int(datetime.datetime.fromisoformat(time.replace("Z", "+00:00")).timestamp() * 1000)),
                           "message_id": message["Message-ID"], "subject": message["Subject"], "to": message["To"]})
        return id

    def reply(self, sender, time, text, html=None, number=0, subject=None, is_linked=True, is_direct=False, labels=("INBOX",), result="pass"):
        """Somebody answers the message with this number. is_linked is whether their program says which one it is, and is_direct
        whether it only goes to the instructor, and not through the group. result is the one of Google's check of the sender.
        returns the number of the new one"""
        original = self.mails[number]
        message = email.message.EmailMessage()
        name, _, domain = original["to"].partition("@")
        # Gmail writes its own at the top
        message["Authentication-Results"] = checked(sender, result) if is_direct else checked(
            original["to"], envelope=f"{name}+bncBCXKBSWT7APBBRHP4DMQMGQE24FV4FY@{domain}")
        message["Subject"] = subject or "Re: " + original["subject"]
        message["To"] = self.email if is_direct else original["to"]
        if is_direct:
            message["From"] = f"Somebody <{sender}>"
        else:
            # as for the schools that don't allow others to send in their name
            message["From"] = f"'Somebody' via {name} <{original['to']}>"
            message["X-Original-Sender"] = sender
            message["X-Original-Authentication-Results"] = checked(sender, result)
            message["List-ID"] = f"<{name}.{domain}>"
        if is_linked:
            message["References"] = f"<other@mail.test> {original['message_id']}"
            message["In-Reply-To"] = original["message_id"]
        message.set_content(text)
        if html:
            message.add_alternative(html, subtype="html")
        self.add_mail(message, time, list(labels))
        return len(self.mails) - 1

    def keep(self, data):
        """Return the id of a part that is not in the message itself"""
        self.parts[str(len(self.parts))] = data
        return str(len(self.parts) - 1)

    def get_part(self, body, params, message, id):
        assert any(mail["id"] == message for mail in self.mails)
        return {"size": 9, "data": self.parts[id]}

    def get_message(self, body, params, id):
        mail = next(mail for mail in self.mails if mail["id"] == id)
        assert params == {"format": "metadata", "metadataHeaders": "Message-ID"}
        return {"id": id, "payload": {"headers": [h for h in mail["payload"]["headers"] if h["name"].lower() == "message-id"]}}

    def find_mails(self, query, everywhere):
        """Return the ids of the threads"""
        found = re.fullmatch(r'from:me to:(\S+) subject:"([^"]*)"|\{list:(\S+) to:\3 cc:\3\} after:(\d+)', query)
        to, subject, group, after = found.groups()

        def has_address(mail):
            return any((to or group) in header["value"].lower() for header in mail["payload"]["headers"] if header["name"] in ("To", "Cc"))
        return dict.fromkeys(mail["threadId"] for mail in self.mails if has_address(mail) and (
            "SENT" in mail["labelIds"] and simple(subject) in simple(mail["subject"]) if to else int(mail["internalDate"]) >= int(after) * 1000)
            and (everywhere or not {"TRASH", "SPAM"}.intersection(mail["labelIds"])))

    def list_threads(self, body, params):
        if not params["q"].startswith("in:inbox"):
            return self.page([{"id": id} for id in self.find_mails(params["q"], params.get("includeSpamTrash") == "true")], "threads", params)
        words = re.fullmatch(r'in:inbox subject:"([^"]*)"', params["q"])[1]
        return self.page([{"id": id} for id, thread in self.threads.items()
                          if "INBOX" in thread["labels"] and simple(words) in simple(thread["subject"])], "threads", params)

    def get_thread(self, body, params, id):
        if params == {"format": "full"}:
            return {"id": id, "messages": [{key: mail[key] for key in ("id", "threadId", "labelIds", "internalDate", "payload")}
                                           for mail in self.mails if mail["threadId"] == id]}
        assert params == {"format": "metadata", "metadataHeaders": "Subject"}
        return {"id": id, "messages": [{"internalDate": str(date), "payload": {"headers": [
            {"name": "Subject", "value": self.threads[id]["subject"]}]}} for date in self.threads[id]["dates"]]}

    def change_thread(self, body, params, id):
        assert body == {"removeLabelIds": ["INBOX"]}
        self.threads[id]["labels"].remove("INBOX")
        return {"id": id}

    def gmail_profile(self, body, params):
        return {"emailAddress": self.email, "messagesTotal": 3}

    handlers = {
        r"GET https://www.googleapis.com/drive/v3/about": about,
        r"DELETE https://www.googleapis.com/drive/v3/files/([^/]+)": delete_file,
        r"POST https://forms.googleapis.com/v1/forms": create_form,
        r"POST https://forms.googleapis.com/v1/forms/([^/:]+):batchUpdate": update_form,
        r"GET https://forms.googleapis.com/v1/forms/([^/:]+)/responses": get_responses,
        r"GET https://forms.googleapis.com/v1/forms/([^/:]+)": get_form,
        r"POST https://forms.googleapis.com/v1/forms/([^/:]+):setPublishSettings": publish_form,
        r"POST https://sheets.googleapis.com/v4/spreadsheets": create_sheet,
        r"GET https://sheets.googleapis.com/v4/spreadsheets/([^/:]+)": read_sheet,
        r"POST https://sheets.googleapis.com/v4/spreadsheets/([^/:]+):batchUpdate": update_sheet,
        r"POST https://www.googleapis.com/drive/v3/files": create_file,
        r"GET https://www.googleapis.com/drive/v3/files/([^/]+)": get_file,
        r"GET https://www.googleapis.com/drive/v3/files/([^/]+)/export": export_file,
        r"POST https://www.googleapis.com/drive/v3/files/([^/]+)/copy": copy_file,
        r"GET https://www.googleapis.com/drive/v3/files": list_files,
        r"PATCH https://www.googleapis.com/drive/v3/files/([^/]+)": change_file,
        r"GET https://www.googleapis.com/drive/v3/files/([^/]+)/permissions": get_permissions,
        r"POST https://www.googleapis.com/drive/v3/files/([^/]+)/permissions": share_file,
        r"DELETE https://www.googleapis.com/drive/v3/files/([^/]+)/permissions/([^/]+)": unshare_file,
        r"GET https://www.googleapis.com/calendar/v3/calendars/([^/]+)/events": list_events,
        r"POST https://www.googleapis.com/calendar/v3/calendars/([^/]+)/events": save_event,
        r"PUT https://www.googleapis.com/calendar/v3/calendars/([^/]+)/events/([^/]+)": save_event,
        r"DELETE https://www.googleapis.com/calendar/v3/calendars/([^/]+)/events/([^/]+)": delete_event,
        r"POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send": send_mail,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/threads": list_threads,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/threads/([^/]+)": get_thread,
        r"POST https://gmail.googleapis.com/gmail/v1/users/me/threads/([^/]+)/modify": change_thread,
        r"POST https://www.googleapis.com/calendar/v3/calendars": create_calendar,
        r"POST https://www.googleapis.com/calendar/v3/calendars/([^/]+)/acl": share_calendar,
        r"DELETE https://www.googleapis.com/calendar/v3/calendars/([^/]+)": delete_calendar,
        r"GET https://cloudidentity.googleapis.com/v1/groups/-/memberships:searchDirectGroups": my_groups,
        r"GET https://cloudidentity.googleapis.com/v1/groups/([^/]+)/memberships": get_members,
        r"POST https://cloudidentity.googleapis.com/v1/groups/([^/]+)/memberships": add_member,
        r"GET https://cloudidentity.googleapis.com/v1/groups/([^/]+)/memberships:lookup": lookup_member,
        r"DELETE https://cloudidentity.googleapis.com/v1/groups/([^/]+)/memberships/([^/]+)": remove_member,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/messages/([^/]+)": get_message,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/messages/([^/]+)/attachments/([^/]+)": get_part,
        r"GET https://cloudidentity.googleapis.com/v1/groups/([^/]+)": get_group,
        r"PATCH https://cloudidentity.googleapis.com/v1/groups/([^/]+)": change_group,
        r"GET https://cloudidentity.googleapis.com/v1/groups:lookup": lookup_group,
        r"POST https://cloudidentity.googleapis.com/v1/groups": create_group,
        r"DELETE https://cloudidentity.googleapis.com/v1/groups/([^/]+)": delete_group,
        r"GET https://gmail.googleapis.com/gmail/v1/users/me/profile": gmail_profile,
    }
